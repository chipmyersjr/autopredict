"""Durable historical job admission, ownership, and progress."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.models import (HistoricalSyncPartition, HistoricalSyncRequest, HistoricalSyncRun,
                        HistoricalSyncWork, ProviderCallReservation)
from app.refresh_admission import OwnershipLost


LEAGUE = "ncaab"
ACTIVE = ("queued", "running")
LEASE = timedelta(minutes=4)


def db_now(session):
    return session.scalar(select(func.clock_timestamp()))


def start(session, request_id):
    # Serialize admission even when the league has no existing job row.
    session.execute(select(func.pg_advisory_xact_lock(13001, 2)))
    alias = session.get(HistoricalSyncRequest, (LEAGUE, request_id))
    if alias is not None:
        return session.get(HistoricalSyncRun, alias.run_id)
    run = session.scalar(select(HistoricalSyncRun).where(
        HistoricalSyncRun.league == LEAGUE, HistoricalSyncRun.request_id == request_id))
    if run is None:
        run = session.scalar(select(HistoricalSyncRun).where(
            HistoricalSyncRun.league == LEAGUE, HistoricalSyncRun.status.in_(ACTIVE)).with_for_update())
    if run is None:
        run = HistoricalSyncRun(league=LEAGUE, request_id=request_id)
        session.add(run)
        session.flush()
    session.add(HistoricalSyncRequest(league=LEAGUE, request_id=request_id, run_id=run.id))
    return run


def finish_dispatches(session, run_id, now):
    session.execute(update(ProviderCallReservation).where(
        ProviderCallReservation.historical_run_id == run_id,
        ProviderCallReservation.status == "dispatched",
    ).values(status="unknown", finished_at=now))


def finish(session, run, now, status, *, error=None):
    finish_dispatches(session, run.id, now)
    if status in {"canceled", "failed"}:
        session.execute(update(HistoricalSyncPartition).where(
            HistoricalSyncPartition.last_run_id == run.id, HistoricalSyncPartition.status == "running",
        ).values(status=status, error=error))
        session.execute(update(HistoricalSyncWork).where(
            HistoricalSyncWork.run_id == run.id, HistoricalSyncWork.status == "running",
        ).values(status=status, error=error))
    run.status, run.finished_at = status, now
    run.owner_token = run.lease_expires_at = None
    run.error = error


def cancel(session, run_id):
    run = session.get(HistoricalSyncRun, run_id, with_for_update=True)
    if run is not None and run.status in ACTIVE:
        now = db_now(session)
        run.cancel_requested_at = now
        finish(session, run, now, "canceled")
    return run


@dataclass(frozen=True)
class HistoricalClaim:
    run_id: UUID
    token: UUID
    generation: int


def claim_next(engine):
    with Session(engine) as session, session.begin():
        now = db_now(session)
        run = session.scalar(select(HistoricalSyncRun).where(
            HistoricalSyncRun.league == LEAGUE,
            or_(HistoricalSyncRun.status == "queued",
                (HistoricalSyncRun.status == "running") & (HistoricalSyncRun.lease_expires_at <= now)),
        ).order_by(HistoricalSyncRun.created_at, HistoricalSyncRun.id).with_for_update(skip_locked=True).limit(1))
        if run is None:
            return None
        finish_dispatches(session, run.id, now)
        run.status = "running"
        run.started_at = run.started_at or now
        run.generation += 1
        run.owner_token = uuid4()
        run.lease_expires_at = now + LEASE
        return HistoricalClaim(run.id, run.owner_token, run.generation)


class HistoricalOwner:
    def __init__(self, engine, claim):
        self.engine, self.claim = engine, claim
        self.run_id = claim.run_id

    @contextmanager
    def transaction(self, *, renew=True):
        with Session(self.engine) as session, session.begin():
            run = session.get(HistoricalSyncRun, self.run_id, with_for_update=True)
            now = db_now(session)
            if (run is None or run.status != "running" or run.owner_token != self.claim.token
                    or run.generation != self.claim.generation or run.lease_expires_at <= now):
                raise OwnershipLost()
            yield session
            if renew and run.status == "running":
                session.flush()
                renewed_at = db_now(session)
                if renewed_at >= run.lease_expires_at:
                    raise OwnershipLost()
                run.lease_expires_at = renewed_at + LEASE

    def release(self):
        with self.transaction(renew=False) as session:
            run = session.get(HistoricalSyncRun, self.run_id)
            run.lease_expires_at = db_now(session)
