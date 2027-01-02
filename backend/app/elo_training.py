"""Durable, local Elo training and atomic strategy version publication."""

import logging
from dataclasses import asdict, dataclass
from uuid import UUID, uuid4

from pydantic import TypeAdapter
from sqlalchemy import or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.elo import EloDataError, EloParameters, EloSnapshot, result_fingerprint
from app.elo_data import load_elo_snapshot
from app.elo_evaluation import evaluate_elo
from app.historical_jobs import LEASE, db_now
from app.models import EloTrainingJob, Strategy, StrategyVersion
from app.monitor import Operation
from app.strategy_versions import latest_version


logger = logging.getLogger(__name__)
SNAPSHOT = TypeAdapter(EloSnapshot)


@dataclass(frozen=True)
class TrainingClaim:
    job_id: UUID
    token: UUID


def claim_next(engine, *, kind="elo"):
    with Session(engine) as session, session.begin():
        now = db_now(session)
        job = session.scalar(select(EloTrainingJob).where(
            EloTrainingJob.strategy_id.in_(select(Strategy.id).where(Strategy.type == kind)),
            or_(EloTrainingJob.status == "queued",
                (EloTrainingJob.status == "running") & (EloTrainingJob.lease_expires_at <= now)),
        ).order_by(EloTrainingJob.created_at, EloTrainingJob.id)
            .limit(1).with_for_update(skip_locked=True))
        if job is None:
            return None
        job.status = "running"
        job.owner_token = uuid4()
        job.lease_expires_at = now + LEASE
        return TrainingClaim(job.id, job.owner_token)


def _owned_job(session, claim):
    # The processing transaction can hold this lock during replay without
    # blocking request aliases, which only need a foreign-key key-share lock.
    job = session.get(EloTrainingJob, claim.job_id, with_for_update={"key_share": True})
    if job is not None and job.status == "running" and job.owner_token == claim.token:
        return job
    return None


def _freeze_inputs(session, job, cutoff):
    if job.started_at is None:
        # Large historical reads and their snapshot writes have a dedicated
        # statement budget. The API keeps the normal short timeout.
        session.execute(text("SET LOCAL statement_timeout = '2min'"))
        snapshot = load_elo_snapshot(session, start_season=job.settings["start_season"], cutoff=cutoff)
        job.snapshot = SNAPSHOT.dump_python(snapshot, mode="json")
        job.started_at = cutoff
    job.lease_expires_at = db_now(session) + LEASE


def _finish(job, now, status, *, error=None):
    job.status = status
    job.error = error
    job.finished_at = now
    job.owner_token = job.lease_expires_at = None


def _publish(session, job, snapshot, evaluation):
    latest = latest_version(session, job.strategy_id)
    statement = insert(StrategyVersion).values(
        strategy_id=job.strategy_id, version_number=1 if latest is None else latest.version_number + 1,
        parent_version_id=None if latest is None else latest.id,
        description="Score-aware Elo training",
        config={
            **evaluation.report,
            "league": job.league,
            "start_season": job.settings["start_season"],
            "rating_adjustment": "margin_of_victory",
            "ratings": evaluation.ratings,
            "calibration": asdict(evaluation.calibration),
            "result_fingerprint": result_fingerprint(snapshot.games),
        },
    ).returning(StrategyVersion.id)
    version_id = session.execute(statement).scalar_one()
    finished_at = db_now(session)
    job.version_id = version_id
    _finish(job, finished_at, "completed")


def process_claim(engine, claim):
    error = "training_failed"
    observation = None
    try:
        with Session(engine) as session, session.begin():
            job = _owned_job(session, claim)
            cutoff = db_now(session)
            if job is None or cutoff >= job.lease_expires_at:
                return
            observation = Operation("elo_training_started", job_id=str(job.id), league=job.league,
                                    start_status="running")
            _freeze_inputs(session, job, cutoff)
        with Session(engine) as session, session.begin():
            job = _owned_job(session, claim)
            if job is None or db_now(session) >= job.lease_expires_at:
                return
            # Reclaim skips locked rows while replay is active. A dead worker
            # releases the lock and the next owner uses the saved snapshot.
            snapshot = SNAPSHOT.validate_python(job.snapshot)
            parameters = EloParameters(k=job.settings["k"], home_advantage=job.settings["home_advantage"],
                                       carry=job.settings["carry"])
            evaluation = evaluate_elo(snapshot, parameters)
            error = "publication_failed"
            _publish(session, job, snapshot, evaluation)
    except EloDataError:
        error = "insufficient_data"
    except Exception as exc:
        cause = exc.orig if isinstance(exc, DBAPIError) else exc
        logger.error("Elo training job %s failed (%s, %s, SQLSTATE %s)", claim.job_id,
                     error, type(cause).__name__, getattr(cause, "sqlstate", None))
    else:
        observation.finish("completed")
        return

    with Session(engine) as session, session.begin():
        job = _owned_job(session, claim)
        if job is None:
            return
        _finish(job, db_now(session), "failed", error=error)
    if observation is not None:
        observation.finish("failed")


def work_once(engine, *, artifact_dir=None, stopping=None):
    claim = claim_next(engine)
    if claim is not None:
        process_claim(engine, claim)
        return
    claim = claim_next(engine, kind="xgboost")
    if claim is not None:
        from app.settings import Settings
        from app.xgboost_training import process_claim as train_xgboost

        train_xgboost(engine, claim, artifact_dir or Settings(_env_file=None).model_artifact_dir,
                      stopping=stopping)
