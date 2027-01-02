"""Fit XGBoost under a fenced statistical training claim and publish an immutable version."""

from datetime import datetime
import json
import logging
import math
import multiprocessing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.elo_training import _finish, _owned_job
from app.historical_jobs import LEASE, db_now
from app.model_artifacts import write_xgboost_bytes
from app.models import StatisticalTrainingJob, StrategyVersion
from app.monitor import Operation
from app.strategy_versions import latest_version
from app.xgboost_data import load_xgboost_features
from app.xgboost_features import FeatureRow
from app.xgboost_fit import FitSettings, InsufficientTrainingData, fit_model


logger = logging.getLogger(__name__)
FIT_BUDGET_SECONDS = 30 * 60


class ClaimStopped(Exception):
    pass


def _freeze(engine, claim, *, on_start=None):
    # Read the snapshot without a job lock so the API can cancel during replay.
    with Session(engine) as session:
        job = session.get(StatisticalTrainingJob, claim.job_id)
        now = db_now(session)
        if (job is None or job.status != "running" or job.owner_token != claim.token
                or now >= job.lease_expires_at):
            raise ClaimStopped
        if on_start is not None:
            on_start(job)
        if job.started_at is not None:
            return job.started_at, tuple(
                FeatureRow(game_id, datetime.fromisoformat(tip),
                           tuple(math.nan if v is None else v for v in values),
                           margin, datetime.fromisoformat(available) if available else None)
                for game_id, tip, values, margin, available in job.snapshot["rows"]
            )
        session.execute(text("SET LOCAL statement_timeout = '2min'"))
        rows = load_xgboost_features(session, start_season=1, cutoff=now)
    with Session(engine) as session, session.begin():
        job = _owned_job(session, claim)
        renewed_at = db_now(session)
        if job is None or renewed_at >= job.lease_expires_at:
            raise ClaimStopped
        session.execute(text("SET LOCAL statement_timeout = '2min'"))
        job.snapshot = {"rows": [
            [row.game_id, row.tip.isoformat(), [v if math.isfinite(v) else None for v in row.values],
             row.margin, row.result_available_at.isoformat() if row.result_available_at else None]
            for row in rows
        ]}
        job.started_at = now
        job.lease_expires_at = renewed_at + LEASE
    return now, rows


def _fit_child(directory, rows, settings):
    try:
        model, report = fit_model(rows, settings)
    except InsufficientTrainingData:
        (directory / "insufficient_data").touch()
        return
    except Exception as exc:
        logger.error("XGBoost fit failed (%s)", type(exc).__name__)
        return
    model.save_model(directory / "model.ubj")
    (directory / "report.json").write_text(json.dumps(report, allow_nan=False), encoding="utf-8")


def _bounded_fit(rows, settings, check_claim, budget):
    # Native calls can spend time outside Python callbacks. Isolate them so a
    # cancellation or deadline can stop CPU work even inside a native call.
    context = multiprocessing.get_context("spawn")
    deadline = monotonic() + budget
    with TemporaryDirectory(prefix="autopredict-xgboost-") as temporary:
        directory = Path(temporary)
        child = context.Process(target=_fit_child, args=(directory, rows, settings), daemon=True)
        child.start()
        try:
            while child.is_alive():
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError
                child.join(min(1, remaining))
                if child.is_alive():
                    check_claim()
            if monotonic() >= deadline:
                raise TimeoutError
            check_claim()
            report = directory / "report.json"
            if child.exitcode == 0 and report.is_file():
                return "completed", ((directory / "model.ubj").read_bytes(),
                                     json.loads(report.read_text(encoding="utf-8")))
            if child.exitcode == 0 and (directory / "insufficient_data").is_file():
                return "insufficient_data", None
            return "training_failed", None
        finally:
            if child.is_alive():
                child.kill()
            child.join()
            child.close()


def process_claim(engine, claim, artifact_dir, *, settings=FitSettings(), stopping=None):
    next_renewal = monotonic() + 30
    observation = None
    rows = None

    def observe_start(job):
        nonlocal observation
        observation = Operation("xgboost_training_started", job_id=str(job.id), league=job.league,
                                start_status="running")

    def observe_result(status, **attributes):
        if observation is not None:
            # Count frozen inputs before column selection, even on fit failure.
            if rows is not None:
                try:
                    attributes.update(
                        eligible_games=sum(row.margin is not None for row in rows),
                        missing_feature_values=sum(
                            not math.isfinite(value) for row in rows for value in row.values
                        ),
                    )
                except Exception:
                    pass
            observation.finish(status, **attributes)

    def check_claim():
        nonlocal next_renewal
        if stopping is not None and stopping():
            raise ClaimStopped
        if monotonic() >= next_renewal:
            with Session(engine) as session, session.begin():
                job = _owned_job(session, claim)
                now = db_now(session)
                if job is None or now >= job.lease_expires_at:
                    raise ClaimStopped
                job.lease_expires_at = now + LEASE
            next_renewal = monotonic() + 30
            return
        with Session(engine) as session:
            job = session.get(StatisticalTrainingJob, claim.job_id)
            if job is None or job.status != "running" or job.owner_token != claim.token:
                raise ClaimStopped

    error = "training_failed"
    try:
        cutoff, rows = _freeze(engine, claim, on_start=observe_start)
        check_claim()
        status, result = _bounded_fit(rows, settings, check_claim, FIT_BUDGET_SECONDS)
        if status != "completed":
            error = status
        else:
            data, report = result
            error = "publication_failed"
            with Session(engine) as session, session.begin():
                job = _owned_job(session, claim)
                now = db_now(session)
                if job is None or now >= job.lease_expires_at:
                    observe_result("interrupted", reason="claim_stopped")
                    return
                latest = latest_version(session, job.strategy_id)
                version_id = uuid4()
                checksum = write_xgboost_bytes(artifact_dir, version_id, data)
                session.add(StrategyVersion(
                    id=version_id, strategy_id=job.strategy_id,
                    version_number=1 if latest is None else latest.version_number + 1,
                    parent_version_id=None if latest is None else latest.id,
                    description="XGBoost margin model training",
                    config={**report, "league": job.league, "cutoff": cutoff.isoformat(),
                            "artifact_checksum": checksum, "artifact_format": "ubj",
                            "tuning_budget_seconds": FIT_BUDGET_SECONDS},
                ))
                try:
                    session.flush()
                    finished_at = db_now(session)
                    job.version_id = version_id
                    _finish(job, finished_at, "completed")
                    session.flush()
                except Exception:
                    # No commit was attempted, so no version can reference this file.
                    (artifact_dir / f"{version_id}.ubj").unlink(missing_ok=True)
                    raise
            observe_result("completed", strategy_version=str(version_id))
            return
    except ClaimStopped:
        # A cancel has already finished the job. On worker shutdown allow
        # another worker to reclaim the same frozen inputs immediately.
        with Session(engine) as session, session.begin():
            job = _owned_job(session, claim)
            if job is not None:
                job.lease_expires_at = db_now(session)
        observe_result("interrupted", reason="claim_stopped")
        return
    except TimeoutError:
        if error == "training_failed":
            error = "training_timeout"
    except Exception as exc:
        cause = exc.orig if isinstance(exc, DBAPIError) else exc
        logger.error("XGBoost training job %s failed (%s, %s, SQLSTATE %s)", claim.job_id,
                     error, type(cause).__name__, getattr(cause, "sqlstate", None))

    with Session(engine) as session, session.begin():
        job = _owned_job(session, claim)
        if job is not None:
            _finish(job, db_now(session), "failed", error=error)
    if job is None:
        observe_result("interrupted", reason="claim_stopped")
    else:
        observe_result("failed", reason=error)
