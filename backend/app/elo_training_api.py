"""Manual training admission, polling, and artifact views."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_session
from app.elo import result_fingerprint
from app.elo_data import load_elo_snapshot
from app.elo_training import _finish
from app.historical_jobs import ACTIVE, db_now
from app.models import EloTrainingJob, EloTrainingRequest, Strategy
from app.schemas import EloTrainingCreate, EloTrainingResponse, XGBoostTrainingCreate
from app.strategy_versions import latest_version


router = APIRouter(prefix="/strategies", tags=["Strategies"])
DatabaseSession = Annotated[Session, Depends(get_session)]
MESSAGES = {
    "insufficient_data": "Import more varied eligible Division I finals across distinct game days and retry.",
    "training_failed": "The worker could not train this model. Check worker diagnostics and retry.",
    "publication_failed": "The trained model could not be published. Check worker diagnostics and retry.",
    "training_timeout": "Training exceeded its 30-minute CPU tuning budget. Retry when local CPU resources are available.",
}


def training_view(job):
    view = EloTrainingResponse.model_validate(job)
    view.message = MESSAGES.get(job.error)
    return view


@router.post("/{strategy_id}/training", response_model=EloTrainingResponse, status_code=202)
def start_training(strategy_id: UUID, body: EloTrainingCreate | XGBoostTrainingCreate, session: DatabaseSession):
    strategy = session.get(Strategy, strategy_id, with_for_update={"key_share": True})
    if strategy is None:
        raise HTTPException(404, "Strategy not found")
    if strategy.type not in {"elo", "xgboost"}:
        raise HTTPException(422, "Training requires a statistical strategy")
    if strategy.type == "elo" and not isinstance(body, EloTrainingCreate):
        raise HTTPException(422, "Elo training requires start_season")
    if strategy.type == "xgboost" and isinstance(body, EloTrainingCreate):
        raise HTTPException(422, "XGBoost training uses fixed internal settings")
    settings = body.model_dump(exclude={"league", "request_id"})
    request = session.get(EloTrainingRequest, (strategy_id, body.request_id))
    if request is not None:
        job = session.get(EloTrainingJob, request.job_id)
        if job.settings != settings:
            raise HTTPException(409, "Request ID already used with different training settings")
        return training_view(job)
    if not strategy.is_active:
        raise HTTPException(409, "Strategy inactive")
    job = session.scalar(select(EloTrainingJob).where(
        EloTrainingJob.strategy_id == strategy_id, EloTrainingJob.status.in_(ACTIVE)))
    if job is None:
        job = EloTrainingJob(strategy_id=strategy_id, league=body.league, settings=settings,
                             created_at=db_now(session))
        session.add(job)
        session.flush()
    elif job.settings != settings:
        raise HTTPException(409, "Training with different settings is already active")
    session.add(EloTrainingRequest(strategy_id=strategy_id, request_id=body.request_id, job_id=job.id))
    view = training_view(job)
    session.commit()
    return view


@router.get("/{strategy_id}/training/{job_id}", response_model=EloTrainingResponse)
def read_training(strategy_id: UUID, job_id: UUID, session: DatabaseSession):
    job = session.get(EloTrainingJob, job_id)
    if job is None or job.strategy_id != strategy_id or session.get(Strategy, strategy_id).type not in {"elo", "xgboost"}:
        raise HTTPException(404, "Training job not found")
    return training_view(job)


@router.post("/{strategy_id}/training/{job_id}/cancel", response_model=EloTrainingResponse)
def cancel_training(strategy_id: UUID, job_id: UUID, session: DatabaseSession):
    strategy = session.get(Strategy, strategy_id, with_for_update={"key_share": True})
    if strategy is None or strategy.type != "xgboost":
        raise HTTPException(404, "Training job not found")
    job = session.get(EloTrainingJob, job_id, with_for_update={"key_share": True})
    if job is None or job.strategy_id != strategy_id:
        raise HTTPException(404, "Training job not found")
    if job.status in ACTIVE:
        _finish(job, db_now(session), "cancelled")
        session.flush()
    view = training_view(job)
    session.commit()
    return view


def version_staleness(session, versions):
    if not versions:
        return {}
    starts = {version.config["start_season"] for version in versions}
    current = load_elo_snapshot(session, start_season=min(starts), cutoff=db_now(session), include_market=False)
    fingerprints = {start: result_fingerprint(game for game in current.games if game.season >= start)
                    for start in starts}
    return {version.id: version.config["result_fingerprint"] != fingerprints[version.config["start_season"]]
            for version in versions}


def strategy_training_detail(session, strategy_id, kind="elo"):
    job = session.scalar(select(EloTrainingJob).where(EloTrainingJob.strategy_id == strategy_id)
                         .order_by(EloTrainingJob.created_at.desc(), EloTrainingJob.id.desc()).limit(1))
    latest = latest_version(session, strategy_id)
    artifact = None
    if latest is not None and kind == "xgboost":
        artifact = {key: latest.config[key] for key in (
            "league", "cutoff", "code_version", "package_version", "coverage", "splits", "metrics",
        )}
        artifact.update(id=latest.id, version_number=latest.version_number)
    elif latest is not None:
        artifact = {key: latest.config[key] for key in (
            "league", "start_season", "rating_adjustment", "parameters", "cutoff", "code_version",
            "fingerprint", "coverage", "splits", "metrics",
        )}
        artifact.update(id=latest.id, version_number=latest.version_number,
                        stale=version_staleness(session, [latest])[latest.id])
    return {
        "latest_training_job_id": job.id if job else None,
        "latest_training_status": job.status if job else None,
        "latest_artifact": artifact,
    }
