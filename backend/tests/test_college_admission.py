"""Shared account admission against disposable PostgreSQL databases."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import httpx
import pytest
from alembic import command
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cbbd import CBBDAdapter, CBBDError
from app.ingress import ProviderClients
from app.models import HistoricalSyncRun, ProviderCallReservation, ProviderQuotaPeriod, WeeklyRefreshBucket
from app.refresh_admission import AdmissionRejected, CollegeBackfillAdmission, RefreshAdmission
from app.settings import Settings


@pytest.fixture
def account(migrated_database):
    engine, _ = migrated_database
    clock = [datetime(2026, 12, 21, 18, tzinfo=UTC)]

    def now():
        return clock[0]

    with Session(engine) as session, session.begin():
        job = HistoricalSyncRun(league="ncaab", request_id=uuid4())
        session.add(job)
        session.flush()
        job_id = job.id
    return engine, clock, job_id, CollegeBackfillAdmission(engine, job_id, clock=now), RefreshAdmission(engine, clock=now)


def test_concurrent_football_and_basketball_backfills_preserve_refresh_reserve(account):
    engine, clock, _, backfill, refresh = account
    with Session(engine) as session, session.begin():
        session.add(ProviderQuotaPeriod(provider="cfbd", period_key="existing", allowance=1000, used=749,
                                        resets_at=clock[0] + timedelta(days=10)))
    providers = ["cfbd", "cbbd"] * 3
    barrier = Barrier(len(providers))

    def attempt(provider):
        barrier.wait(timeout=5)
        try:
            call_id = backfill.start_call(provider, "games")
            backfill.finish_call(call_id, succeeded=True)
        except AdmissionRejected as error:
            return error.reason
        return "accepted"

    with ThreadPoolExecutor(max_workers=len(providers)) as executor:
        assert sorted(executor.map(attempt, providers)) == ["accepted"] + ["provider_budget"] * 5

    with refresh.acquire() as owner:
        first = owner.start_call("cfbd", "games")
        owner.finish_call(first, succeeded=True)
        for _ in range(149):
            call = owner.start_call("cbbd", "games")
            owner.finish_call(call, succeeded=True)
        with pytest.raises(AdmissionRejected, match="provider_budget"):
            owner.start_call("cfbd", "games")
        odds = owner.start_call("odds", "odds")
        owner.finish_call(odds, succeeded=True)

    with Session(engine) as session:
        periods = {row.provider: row for row in session.scalars(select(ProviderQuotaPeriod))}
        assert (periods["cfbd"].used, periods["cfbd"].reserved, periods["odds"].used) == (900, 0, 1)
        assert session.scalar(select(WeeklyRefreshBucket.accepted_attempts)) == 1


def test_refresh_and_historical_call_share_first_period_and_reset(account):
    engine, clock, _, backfill, refresh = account
    barrier = Barrier(2)

    def basketball():
        barrier.wait(timeout=5)
        return backfill.start_call("cbbd", "games/schedule")

    def football():
        with refresh.acquire() as owner:
            barrier.wait(timeout=5)
            call = owner.start_call("cfbd", "info")
            owner.finish_call(call, succeeded=True)
            return call

    with ThreadPoolExecutor(max_workers=2) as executor:
        basketball_call = executor.submit(basketball)
        football_call = executor.submit(football)
        old_call, refresh_call = basketball_call.result(), football_call.result()

    with Session(engine) as session:
        old_period, = session.scalars(select(ProviderQuotaPeriod)).all()
        assert old_period.used == 2
        assert old_period.resets_at == datetime(2027, 1, 1, tzinfo=UTC)
        assert session.get(ProviderCallReservation, refresh_call).quota_period_id == old_period.id
        assert session.get(ProviderCallReservation, old_call).status == "dispatched"
    clock[0] = old_period.resets_at
    new_call = backfill.start_call("cbbd", "games/schedule")
    backfill.finish_call(old_call, succeeded=False, remaining=0, http_status=429)
    backfill.finish_call(new_call, succeeded=True)

    with Session(engine) as session:
        current = session.scalar(select(ProviderQuotaPeriod).where(ProviderQuotaPeriod.is_current))
        assert current.id != old_period.id and current.used == 1 and current.reported_remaining is None
        assert current.resets_at == datetime(2027, 2, 1, tzinfo=UTC)
        assert session.get(ProviderCallReservation, old_call).quota_period_id == old_period.id
        assert session.get(ProviderCallReservation, new_call).quota_period_id == current.id


def test_configurable_reserve_protects_against_outstanding_refresh_reservations(account):
    engine, clock, job_id, _, refresh = account
    backfill = CollegeBackfillAdmission(engine, job_id, refresh_reserve=200, clock=lambda: clock[0])
    with Session(engine) as session, session.begin():
        session.add(ProviderQuotaPeriod(provider="cfbd", period_key="existing", allowance=1000, used=699,
                                        resets_at=clock[0] + timedelta(days=10)))
    with refresh.acquire() as owner:
        owner.reserve_call("cfbd", "games")
        with pytest.raises(AdmissionRejected, match="provider_budget"):
            backfill.start_call("cbbd", "lines")
    call = backfill.start_call("cbbd", "lines")
    backfill.finish_call(call, succeeded=False)
    with pytest.raises(AdmissionRejected, match="provider_budget"):
        backfill.start_call("cfbd", "games")

    with Session(engine) as session:
        assert session.get(ProviderCallReservation, call).status == "unknown"
        assert session.scalar(select(WeeklyRefreshBucket.accepted_attempts)) == 0
        period = session.scalar(select(ProviderQuotaPeriod))
        assert (period.used, period.reserved) == (700, 0)


def test_adapter_throttle_and_exhaustion_are_shared_but_odds_stay_available(account):
    engine, clock, job_id, backfill, refresh = account

    async def fetch(headers):
        transport = httpx.MockTransport(lambda _: httpx.Response(429, headers=headers, text="private"))
        async with ProviderClients(Settings(_env_file=None, cbbd_api_key="fake"),
                                   transport=transport) as clients:
            adapter = CBBDAdapter.for_backfill(clients, engine, job_id, clock=backfill.clock)
            return [page async for page in adapter.schedule_pages(date(2026, 12, 21))]

    with pytest.raises(CBBDError, match="provider_rate_limit"):
        asyncio.run(fetch({"Retry-After": "120"}))
    with refresh.acquire() as owner:
        with pytest.raises(AdmissionRejected, match="provider_rate_limit") as error:
            owner.start_call("cfbd", "games")
        assert error.value.retry_at == clock[0] + timedelta(seconds=120)
        odds = owner.start_call("odds", "odds")
        owner.finish_call(odds, succeeded=True)
    clock[0] += timedelta(seconds=120)
    with pytest.raises(CBBDError, match="provider_budget") as error:
        asyncio.run(fetch({"X-CallLimit-Remaining": "0"}))
    with refresh.acquire() as owner:
        with pytest.raises(AdmissionRejected, match="provider_budget") as rejected:
            owner.start_call("cfbd", "games")
    assert rejected.value.retry_at == error.value.retry_at == datetime(2027, 1, 1, tzinfo=UTC)


def test_upgrade_keeps_existing_usage_and_odds_reset_semantics(migrated_database):
    engine, config = migrated_database
    command.downgrade(config, "0019")
    observed = datetime(2026, 12, 30, tzinfo=UTC)
    with Session(engine) as session, session.begin():
        session.add_all([
            ProviderQuotaPeriod(provider="cfbd", period_key="college", allowance=1000, used=900, checked_at=observed),
            ProviderQuotaPeriod(provider="odds", period_key="odds", allowance=500, used=380, checked_at=observed),
        ])
    command.upgrade(config, "head")
    with Session(engine) as session:
        periods = {row.provider: row for row in session.scalars(select(ProviderQuotaPeriod))}
        assert periods["cfbd"].used == 900
        assert periods["cfbd"].resets_at == datetime(2027, 1, 1, tzinfo=UTC)
        assert periods["odds"].used == 380 and periods["odds"].resets_at is None
