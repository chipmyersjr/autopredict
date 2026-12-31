"""Durable prediction boundaries on generated PostgreSQL databases; no services."""
import asyncio
from concurrent.futures import ProcessPoolExecutor
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from multiprocessing import get_context
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, null, select, text
from sqlalchemy.orm import Session

from app.ingress import PACIFIC
from app.models import Game, PredictionSearch, Run, RunGame, Strategy
from app.predictors import Prediction, PredictionFailure
from app.run_worker import (LostClaim, begin_attempt, claim_next, execution_snapshot,
                            heartbeat, process_claim, release, save_attempt)
from app.seed import demo_games, seed_demo
from app.seed_strategy import RANDOM_STRATEGY_ID, seed_strategy
from app.seed_user import LOCAL_USER_ID, seed_user
from app.strategies import utc_now


@pytest.fixture
def queued(migrated_database):
    engine, _ = migrated_database
    seed_user(engine)
    seed_strategy(engine)
    now = utc_now()
    games = demo_games(now.date())[:2]
    for game in games:
        game.start_time = now + timedelta(days=1)
    seed_demo(engine, games)
    with Session(engine) as session, session.begin():
        run = Run(user_id=LOCAL_USER_ID, strategy_id=RANDOM_STRATEGY_ID,
                  request_id=uuid4(), request_payload={}, starting_bankroll=100,
                  stake_per_bet=10, start_time=now, status="open",
                  execution_status="queued", execution_finished_at=null())
        session.add(run)
        session.flush()
        for position, game in enumerate(reversed(games)):
            session.add(RunGame(run_id=run.id, game_id=game.id, position=position,
                                included_at=now, state="queued"))
        run_id = run.id
    return engine, run_id


def expire(engine, run_id):
    with engine.begin() as connection:
        connection.execute(text("UPDATE runs SET execution_lease_expires_at = clock_timestamp() - interval '1 second' WHERE id=:id"), {"id": run_id})


def snapshot(engine, run_id):
    with Session(engine) as session:
        return execution_snapshot(session, run_id, LOCAL_USER_ID)


def child_claim(url):
    engine = create_engine(url)
    try:
        return claim_next(engine)
    finally:
        engine.dispose()


def test_process_claim_exclusion_and_fencing(queued):
    engine, run_id = queued
    url = engine.url.render_as_string(hide_password=False)
    with ProcessPoolExecutor(2, mp_context=get_context("spawn")) as pool:
        futures = [pool.submit(child_claim, url) for _ in range(2)]
        claims = [f.result(timeout=30) for f in futures]
    assert sum(c is not None for c in claims) == 1
    old = next(c for c in claims if c is not None)
    assert claim_next(engine) is None
    row, value, *_ = begin_attempt(engine, old)
    heartbeat(engine, old)
    expire(engine, run_id)
    with pytest.raises(LostClaim):
        heartbeat(engine, old)
    new = claim_next(engine)
    assert new.generation == old.generation + 1 and new.token != old.token
    for action in (lambda: begin_attempt(engine, old),
                   lambda: release(engine, old),
                   lambda: save_attempt(engine, old, row, prediction=Prediction(selection_id=value.selections[0].selection_id))):
        with pytest.raises(LostClaim):
            action()
    assert snapshot(engine, run_id)["games"][0]["attempts"] == 1


def test_restart_boundaries_and_retained_prediction(queued):
    engine, run_id = queued
    first = claim_next(engine)
    # Crash immediately after claim: no attempt has been spent.
    expire(engine, run_id)
    second = claim_next(engine)
    row, value, *_ = begin_attempt(engine, second)
    assert snapshot(engine, run_id)["games"][0]["attempts"] == 1
    # Crash after durable attempt, before result: the attempt remains spent.
    expire(engine, run_id)
    third = claim_next(engine)
    retried, value, *_ = begin_attempt(engine, third)
    assert retried == row
    save_attempt(engine, third, row, prediction=Prediction(selection_id=value.selections[0].selection_id))
    expire(engine, run_id)
    fourth = claim_next(engine)
    other, *_ = begin_attempt(engine, fourth)
    assert other != row
    expire(engine, run_id)
    fifth = claim_next(engine)
    other_again, *_ = begin_attempt(engine, fifth)
    assert other_again == other
    expire(engine, run_id)
    sixth = claim_next(engine)
    assert begin_attempt(engine, sixth) is None
    progress = snapshot(engine, run_id)
    assert progress["completed_games"] == progress["total_games"] == 2
    assert progress["predicted_games"] == progress["skipped_games"] == 1
    assert [g["attempts"] for g in progress["games"]] == [2, 2]
    with Session(engine) as session:
        saved = session.get(RunGame, row)
        assert saved.validated_prediction["selection_id"] == str(value.selections[0].selection_id)
        assert execution_snapshot(session, run_id, uuid4()) is None


def test_prediction_failure_retry_and_no_open_transaction(queued, monkeypatch):
    import io
    import json
    from app import monitor
    output = io.StringIO()
    monkeypatch.setattr(monitor.logger.handlers[0], 'stream', output)
    engine, run_id = queued
    calls = []

    class Fake:
        async def predict(self, value):
            # An independent connection can lock every worker row during inference.
            with engine.begin() as connection:
                connection.execute(text("SELECT id FROM runs FOR UPDATE NOWAIT"))
                connection.execute(text("SELECT id FROM run_games FOR UPDATE NOWAIT"))
                connection.execute(text("SELECT id FROM games FOR UPDATE NOWAIT"))
            calls.append(value.game_id)
            raise PredictionFailure("research_failed")

    claim = claim_next(engine)
    asyncio.run(process_claim(engine, claim, lambda *_: Fake()))
    progress = snapshot(engine, run_id)
    assert len(calls) == 4
    events = [json.loads(line.removeprefix('MONITOR ')) for line in output.getvalue().splitlines()]
    failures = [event['attributes'] for event in events if event['event'] == 'prediction_failed']
    retries = [event['attributes'] for event in events if event['event'] == 'prediction_retry']
    assert len(failures) == 4 and len(retries) == 2
    assert [event['attempt'] for event in failures] == [1, 2, 1, 2]
    assert [event['next_state'] for event in failures] == ['retrying', 'skipped']*2
    assert all(event['attempt'] == 2 and event['run_id'] == str(run_id) for event in retries)
    assert progress["completed_games"] == progress["skipped_games"] == 2
    assert all(g["attempts"] == 2 and g["skip_reason"] == "research_failed" for g in progress["games"])
    # Repeated reads never invoke a predictor or mutate durable progress.
    assert snapshot(engine, run_id) == progress
    assert len(calls) == 4


def test_retry_progress_order_and_atomic_result_validation(queued):
    engine, run_id = queued
    claim = claim_next(engine)
    initial = snapshot(engine, run_id)
    assert initial["queued_games"] == initial["total_games"] == 2
    row, value, *_ = begin_attempt(engine, claim)
    assert value.game_id == initial["games"][0]["game_id"]
    # A rejected write rolls back, preserving the committed attempt/input.
    with pytest.raises(PredictionFailure):
        save_attempt(engine, claim, row, prediction=Prediction(selection_id=uuid4()))
    progress = snapshot(engine, run_id)
    assert progress["games"][0]["state"] == "analysing"
    assert progress["games"][0]["attempts"] == 1
    save_attempt(engine, claim, row, failure="research_failed")
    assert snapshot(engine, run_id)["retrying_games"] == 1
    row_again, fresh, *_ = begin_attempt(engine, claim)
    assert row_again == row
    decision = Prediction(selection_id=fresh.selections[0].selection_id)
    save_attempt(engine, claim, row, prediction=decision)
    # A duplicate completion cannot overwrite the saved prediction.
    with pytest.raises(LostClaim):
        save_attempt(engine, claim, row, failure="agent_unavailable")
    final = snapshot(engine, run_id)
    assert final["predicted_games"] == final["completed_games"] == 1
    assert final["queued_games"] == 1 and final["retrying_games"] == 0
    assert [g["game_id"] for g in final["games"]] == [g["game_id"] for g in initial["games"]]
    assert 0 <= final["completed_games"] <= final["total_games"]


def test_cancellation_releases_lease_and_restart_spends_only_remaining_attempt(queued):
    engine, run_id = queued
    started = asyncio.Event()

    class Waiting:
        async def predict(self, value):
            started.set()
            await asyncio.Future()

    async def cancel():
        claim = claim_next(engine)
        job = asyncio.create_task(process_claim(engine, claim, lambda *_: Waiting()))
        await started.wait()
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
    asyncio.run(cancel())
    assert snapshot(engine, run_id)["games"][0]["attempts"] == 1
    claim = claim_next(engine)
    assert claim is not None
    row, value, *_ = begin_attempt(engine, claim)
    save_attempt(engine, claim, row, prediction=Prediction(selection_id=value.selections[0].selection_id))
    assert snapshot(engine, run_id)["games"][0]["attempts"] == 2


def test_heartbeat_loss_cancels_prediction_without_late_result(queued, monkeypatch):
    engine, run_id = queued
    cancelled = []

    class Waiting:
        async def predict(self, value):
            try:
                await asyncio.Future()
            finally:
                cancelled.append(True)

    monkeypatch.setattr("app.run_worker.HEARTBEAT_SECONDS", 0.01)
    monkeypatch.setattr("app.run_worker.heartbeat", lambda *_: (_ for _ in ()).throw(LostClaim()))
    with pytest.raises(LostClaim):
        asyncio.run(process_claim(engine, claim_next(engine), lambda *_: Waiting()))
    assert cancelled == [True]
    progress = snapshot(engine, run_id)
    assert progress["predicted_games"] == 0
    assert progress["games"][0]["attempts"] == 1

def test_monthly_search_allowance_rollout_and_year_rollover():
    from app.agent_services import StopRunResearch
    from app.run_worker import reserve_monthly_search

    counts = {"2026-11-30": 50, "2026-12-01": 900}
    for _ in range(67):
        counts = reserve_monthly_search(counts, date(2026, 12, 30))
    assert counts == {"2026-12-01": 900, "2026-12-30": 67}
    with pytest.raises(StopRunResearch, match="usage is 967.*allowance is 967.*December 31 at midnight Pacific time"):
        reserve_monthly_search(counts, date(2026, 12, 30))
    for _ in range(33):
        counts = reserve_monthly_search(counts, date(2026, 12, 31))
    with pytest.raises(StopRunResearch, match="allowance is 1000.*January 1 at midnight Pacific time"):
        reserve_monthly_search(counts, date(2026, 12, 31))
    assert reserve_monthly_search(counts, date(2027, 1, 1)) == {"2027-01-01": 1}


@pytest.mark.parametrize("today,used,ceiling,next_date", [
    (date(2026, 2, 1), 35, 35, "February 2"),
    (date(2028, 2, 1), 34, 34, "February 2"),
    (date(2026, 2, 28), 1000, 1000, "March 1"),
    (date(2028, 2, 29), 1000, 1000, "March 1"),
    (date(2026, 12, 2), 900, 64, "December 28"),
])
def test_first_day_with_monthly_capacity(today, used, ceiling, next_date):
    from app.agent_services import StopRunResearch
    from app.run_worker import reserve_monthly_search

    counts = {today.isoformat(): used}
    with pytest.raises(StopRunResearch, match=f"usage is {used}.*allowance is {ceiling}.*{next_date} at midnight Pacific time"):
        reserve_monthly_search(counts, today)
    assert counts == {today.isoformat(): used}


@pytest.mark.parametrize("window,prior_date,used", [
    (datetime(2026, 12, 31, 8, tzinfo=UTC), "2026-12-30", 967),
    (datetime(2027, 1, 1, 8, tzinfo=UTC), "2026-12-31", 1000),
    (datetime(2027, 7, 1, 7, tzinfo=UTC), "2027-06-30", 1000),
])
def test_reserve_search_changes_allowance_at_pacific_midnight(queued, monkeypatch, window, prior_date, used):
    from app.agent_services import StopRunResearch
    from app.run_worker import reserve_search
    from app.seed_strategy import AGENT_STRATEGY_ID, seed_agent_strategy

    engine, run_id = queued
    seed_agent_strategy(engine)
    now = window - timedelta(seconds=1)
    monkeypatch.setattr("app.run_worker.db_now", lambda session: now)
    with Session(engine) as session, session.begin():
        session.get(Strategy, AGENT_STRATEGY_ID).brave_daily_usage = {prior_date: used}
        for game in session.scalars(select(Game).join(RunGame).where(RunGame.run_id == run_id)):
            game.start_time = window + timedelta(days=1)
    claim = claim_next(engine)
    assert begin_attempt(engine, claim) is not None
    with pytest.raises(StopRunResearch, match=f"allowance is {used}.*midnight Pacific time"):
        reserve_search(engine, claim)
    with Session(engine) as session:
        assert session.get(Run, run_id).search_calls == 0
        assert session.scalars(select(PredictionSearch)).all() == []

    now = window
    reserve_search(engine, claim)
    with Session(engine) as session:
        usage = session.get(Strategy, AGENT_STRATEGY_ID).brave_daily_usage
        expected = {prior_date: used} if window.day != 1 else {}
        assert usage == {**expected, window.date().isoformat(): 1}


def test_search_allowance_cutover_reconciles_saved_counts_and_traces(queued, migrated_database):
    from app.seed_strategy import AGENT_STRATEGY_ID, seed_agent_strategy

    engine, run_id = queued
    _, config = migrated_database
    migration = ScriptDirectory.from_config(config).get_revision("0018").module
    seed_agent_strategy(engine)
    with Session(engine) as session, session.begin():
        account = session.get(Strategy, AGENT_STRATEGY_ID)
        account.brave_daily_usage = {"2027-01-01": 4}
        run_game_id = session.scalars(select(RunGame.id).where(RunGame.run_id == run_id)).first()
        for reserved_at in (
            datetime(2026, 12, 31, 23, tzinfo=UTC),
            datetime(2027, 1, 1, 0, tzinfo=UTC),
        ):
            session.add(PredictionSearch(run_game_id=run_game_id, execution_attempt_id=uuid4(),
                search_number=1, query="Pregame availability", research_purpose="Fixture",
                reserved_at=reserved_at, results=[]))

    with engine.begin() as connection:
        migration.rebucket(connection, ZoneInfo("UTC"), PACIFIC,
                            datetime(2027, 1, 1, 1, tzinfo=UTC))
    with Session(engine) as session:
        # One December trace survives UTC ledger rollover. The January bucket
        # contains one traced and three untraced Pacific December reservations.
        assert session.get(Strategy, AGENT_STRATEGY_ID).brave_daily_usage == {"2026-12-31": 5}
        assert len(session.scalars(select(PredictionSearch)).all()) == 2


def test_search_budget_survives_reclaim_and_blocks_other_runs(queued):
    from app.agent_services import GameSearchLimit, StopRunResearch
    from app.run_worker import reserve_search, stop_research
    from app.seed_strategy import AGENT_STRATEGY_ID, seed_agent_strategy
    from app.models import Strategy
    engine, run_id = queued
    seed_agent_strategy(engine)
    claim = claim_next(engine)
    with Session(engine) as session, session.begin():
        today = session.scalar(text("SELECT clock_timestamp()")).astimezone(PACIFIC).date()
        ceiling = 1000 * today.day // monthrange(today.year, today.month)[1]
        session.get(Strategy, AGENT_STRATEGY_ID).brave_daily_usage = {today.isoformat(): ceiling - 1}
        session.get(Run, run_id).search_calls = 5
    begin_attempt(engine, claim)
    reserve_search(engine, claim)
    expire(engine, run_id)
    claim = claim_next(engine)
    with pytest.raises(StopRunResearch, match="search budget"):
        reserve_search(engine, claim)
    with Session(engine) as session, session.begin():
        session.get(Run, run_id).search_calls = 0
    with pytest.raises(StopRunResearch, match=f"allowance is {ceiling}") as blocked:
        reserve_search(engine, claim)
    stop_research(engine, claim, str(blocked.value))
    assert begin_attempt(engine, claim) is None
    result = snapshot(engine, run_id)
    assert result["skipped_games"] == 2
    assert result["message"] == str(blocked.value)


def test_game_search_budget_survives_retry_and_worker_restart(queued):
    from app.agent_services import GameSearchLimit
    from app.run_worker import reserve_search
    from app.seed_strategy import seed_agent_strategy
    engine, run_id = queued
    seed_agent_strategy(engine)
    claim = claim_next(engine)
    row, *_ = begin_attempt(engine, claim)
    for _ in range(3):
        reserve_search(engine, claim)
    with pytest.raises(GameSearchLimit):
        reserve_search(engine, claim)
    save_attempt(engine, claim, row, failure="agent_unavailable")
    expire(engine, run_id)
    claim = claim_next(engine)
    retry_row, *_ = begin_attempt(engine, claim)
    assert retry_row == row
    with pytest.raises(GameSearchLimit):
        reserve_search(engine, claim)
    with Session(engine) as session:
        assert session.get(Run, run_id).search_calls == 3
        assert session.get(RunGame, row).search_calls == 3


def test_pinned_limits_survive_publication_retry_and_reclaim(queued):
    from app.agent_services import GameSearchLimit
    from app.models import StrategyVersion
    from app.run_worker import reserve_search
    from app.seed_strategy import AGENT_STRATEGY_ID, seed_agent_strategy
    from app.strategy_versions import baseline_config

    engine, run_id = queued
    seed_agent_strategy(engine)
    config = baseline_config("agent", "fixture")
    config.update(max_searches_per_game=2, max_searches_per_run=1)
    with Session(engine) as session, session.begin():
        version = StrategyVersion(strategy_id=AGENT_STRATEGY_ID, version_number=2,
                                  description="Pinned limit", config=config)
        session.add(version)
        session.flush()
        run = session.get(Run, run_id)
        run.strategy_id = AGENT_STRATEGY_ID
        run.strategy_version_id = version.id
    claim = claim_next(engine)
    row, _, kind, captured = begin_attempt(engine, claim)
    assert kind == "agent" and captured == config
    reserve_search(engine, claim)
    with Session(engine) as session, session.begin():
        successor = baseline_config("agent", "other-model")
        session.add(StrategyVersion(strategy_id=AGENT_STRATEGY_ID, version_number=3,
                                    description="Later publication", config=successor))
    save_attempt(engine, claim, row, failure="agent_unavailable")
    expire(engine, run_id)
    claim = claim_next(engine)
    retried, _, _, captured = begin_attempt(engine, claim)
    assert retried == row and captured == config
    with pytest.raises(GameSearchLimit):
        reserve_search(engine, claim)
    with Session(engine) as session:
        assert session.get(Run, run_id).search_calls == 1
        assert session.get(RunGame, row).search_calls == 1


def test_search_evidence_crash_replay_retry_and_immutability(queued):
    from sqlalchemy import select, func
    from sqlalchemy.exc import DBAPIError
    from app.agent_services import SearchResult
    from app.models import PredictionSearch, Strategy
    from app.run_worker import SearchRecorder
    from app.seed_strategy import AGENT_STRATEGY_ID, seed_agent_strategy

    engine, run_id = queued
    seed_agent_strategy(engine)
    claim = claim_next(engine)
    row, *_ = begin_attempt(engine, claim)
    recorder = SearchRecorder(engine, claim)
    before_dispatch = recorder.reserve("QB availability token=private", "Availability")
    dispatched = recorder.reserve("Team efficiency", "Statistics")
    recorder.dispatch(dispatched)
    with pytest.raises(LostClaim):
        recorder.dispatch(dispatched)
    expire(engine, run_id)
    next_claim = claim_next(engine)
    with pytest.raises(LostClaim):
        recorder.finish(dispatched, "successful", [])
    assert begin_attempt(engine, next_claim)[0] == row
    replacement = SearchRecorder(engine, next_claim)
    with pytest.raises(LostClaim):
        replacement.dispatch(before_dispatch)
    final = replacement.reserve("Follow-up", "Injury report")
    replacement.dispatch(final)
    replacement.finish(final, "successful", [SearchResult("private title", "https://example.test/report?token=secret#private", "private snippet")] * 8)
    with Session(engine) as session:
        traces = session.scalars(select(PredictionSearch).order_by(PredictionSearch.reserved_at)).all()
        assert [t.id for t in traces] == [before_dispatch, dispatched, final]
        assert [t.status for t in traces] == ["reserved", "unknown", "successful"]
        assert [t.search_number for t in traces] == [1, 2, 1]
        assert traces[0].execution_attempt_id == traces[1].execution_attempt_id != traces[2].execution_attempt_id
        assert "private" not in traces[0].query
        assert traces[0].executed_at is None and traces[1].completed_at is None
        assert traces[2].completed_at >= traces[2].executed_at >= traces[2].reserved_at
        assert traces[2].results == [{"url": "https://example.test/report"}] * 5
        assert all(not t.evidence_complete for t in traces)
        assert session.get(Run, run_id).search_calls == 3
        assert session.get(RunGame, row).search_calls == 3
        assert sum(session.get(Strategy, AGENT_STRATEGY_ID).brave_daily_usage.values()) == 3
        traces[2].query = "rewrite history"
        with pytest.raises(DBAPIError):
            session.commit()
    save_attempt(engine, next_claim, row, failure="research_failed")
    with Session(engine) as session:
        assert session.get(RunGame, row).state == "skipped"
        assert session.scalar(select(func.count()).select_from(PredictionSearch)) == 3
    with engine.begin() as connection:
        with pytest.raises(DBAPIError), connection.begin_nested():
            connection.execute(text("""
                INSERT INTO prediction_searches
                    (id, run_game_id, execution_attempt_id, search_number, query,
                     research_purpose, reserved_at, results)
                SELECT :id, run_game_id, execution_attempt_id, search_number, query,
                       research_purpose, reserved_at, '[]'::jsonb
                FROM prediction_searches WHERE id = :original
            """), {"id": uuid4(), "original": before_dispatch})


def test_empty_and_failed_http_attempts_are_durable(queued):
    import httpx
    from sqlalchemy import select
    from app.agent_services import BraveSearch, ResearchFailure
    from app.models import PredictionSearch
    from app.run_worker import SearchRecorder
    from app.seed_strategy import seed_agent_strategy
    from app.settings import Settings

    engine, run_id = queued
    seed_agent_strategy(engine)
    claim = claim_next(engine)
    begin_attempt(engine, claim)

    async def run():
        for status, payload in [(200, {"web": {"results": []}}), (500, {})]:
            async with httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda _: httpx.Response(status, json=payload))) as client:
                key = Settings(_env_file=None, brave_search_api_key="fixture").brave_search_api_key
                search = BraveSearch(client, key, None, recorder=SearchRecorder(engine, claim))
                if status == 200:
                    assert await search.web_search("availability", purpose="Injuries") == []
                else:
                    with pytest.raises(ResearchFailure):
                        await search.web_search("efficiency", purpose="Statistics")
    asyncio.run(run())
    with Session(engine) as session:
        traces = session.scalars(select(PredictionSearch).order_by(PredictionSearch.search_number)).all()
        assert [t.status for t in traces] == ["empty", "failed"]
        assert all(t.results == [] and t.completed_at is not None for t in traces)
        assert session.get(Run, run_id).search_calls == 2
