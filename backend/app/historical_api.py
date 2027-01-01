"""Historical job status and coverage from durable, league-scoped records."""

from collections import Counter
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import String, and_, cast, column, func, literal, null, select, table, union, union_all
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.database import get_session
from app.elo_data import load_elo_snapshot
from app.historical_jobs import ACTIVE, LEAGUE, cancel, db_now, start
from app.ingress import CFBD_FREE_CALLS
from app.models import (Game, HistoricalConflict, HistoricalLine, HistoricalSyncPartition, HistoricalSyncRun,
                        HistoricalSyncWork, PlayerGameStat, ProviderQuotaPeriod, TeamGameStat)
from app.refresh_admission import _next_month
from app.settings import Settings


router = APIRouter(prefix="/historical", tags=["Historical data"])
DatabaseSession = Annotated[Session, Depends(get_session)]


class SyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    league: str
    request_id: UUID


def require_league(league):
    if league != LEAGUE:
        raise HTTPException(422, {"reason": "unsupported_league", "message": "Historical sync supports NCAA Basketball."})


def find_job(session, job_id):
    job = session.get(HistoricalSyncRun, job_id)
    if job is None or job.league != LEAGUE:
        raise HTTPException(404, "Historical sync job not found")
    return job


@router.post("/sync", status_code=202)
def start_sync(body: SyncRequest, session: DatabaseSession):
    require_league(body.league)
    job = start(session, body.request_id)
    result = {"job_id": job.id, "status": job.status, "league": job.league}
    session.commit()
    return result


def _work_details(row):
    return dict(source=row.source, dataset=row.dataset, season=row.season, slice_key=row.slice_key)


def job_view(session, job):
    work = HistoricalSyncWork
    totals = dict(rows=0, applied=0, unchanged=0)
    partitions = Counter()
    for status, count, rows, applied, unchanged in session.execute(select(
        work.status, func.count(), func.sum(work.counts["rows"].as_integer()),
        func.sum(work.counts["applied"].as_integer()), func.sum(work.counts["unchanged"].as_integer()),
    ).where(work.run_id == job.id, work.position > 0).group_by(work.status)):
        partitions[status] = count
        for key, value in (("rows", rows), ("applied", applied), ("unchanged", unchanged)):
            totals[key] += value or 0
    current = session.scalar(select(work).where(work.run_id == job.id, work.status != "pending").order_by(
        (work.status == "running").desc(), work.updated_at.desc(), work.position.desc()).limit(1))
    checkpoint = None
    if current:
        checkpoint = {**_work_details(current), "status": current.status, "checkpoint": current.checkpoint}
    errors = session.scalar(select(func.count()).select_from(work).where(
        work.run_id == job.id, work.error.is_not(None)))
    conflicts = session.scalar(select(func.count()).select_from(HistoricalConflict).where(
        HistoricalConflict.sync_run_id == job.id))
    return dict(job_id=job.id, league=job.league, status=job.status, created_at=job.created_at,
                started_at=job.started_at, finished_at=job.finished_at, cancel_requested_at=job.cancel_requested_at,
                planned_partitions=partitions.total(), finished_partitions=sum(
                    count for status, count in partitions.items() if status not in {"pending", "running"}),
                partition_counts=dict(partitions), counts=totals, current_partition=checkpoint,
                error=job.error, error_count=errors + conflicts, conflict_count=conflicts)


@router.get("/sync/{job_id}")
def sync_status(job_id: UUID, session: DatabaseSession):
    return job_view(session, find_job(session, job_id))


@router.post("/sync/{job_id}/cancel")
def cancel_sync(job_id: UUID, session: DatabaseSession):
    find_job(session, job_id)
    # Refresh the identity-map row after taking the lock.
    session.expire_all()
    job = cancel(session, job_id)
    session.commit()
    return job_view(session, job)


@router.get("/sync/{job_id}/errors")
def sync_errors(job_id: UUID, session: DatabaseSession, offset: int = Query(0, ge=0),
                limit: int = Query(50, ge=1, le=100)):
    find_job(session, job_id)
    work, conflict = HistoricalSyncWork, HistoricalConflict
    # Paginate both durable diagnostic sources with one deterministic order.
    rows = union_all(
        select(literal(0).label("kind"), work.position.label("position"), cast(null(), String).label("conflict_id"),
               work.source.label("source"), work.dataset.label("dataset"), work.season.label("season"),
               work.slice_key.label("slice_key"), work.status.label("status"), work.error.label("error"),
               cast(null(), String).label("reason"), cast(null(), String).label("game_id"),
               cast(null(), String).label("resolved_at"))
        .where(work.run_id == job_id, work.error.is_not(None)),
        select(literal(1), null(), cast(conflict.id, String), conflict.provider, null(), null(), null(), null(),
               cast(null(), JSONB), conflict.reason, cast(conflict.game_id, String), cast(conflict.resolved_at, String))
        .where(conflict.sync_run_id == job_id),
    ).subquery()
    total = session.scalar(select(func.count()).select_from(rows))
    items = []
    for row in session.execute(select(rows).order_by(rows.c.kind, rows.c.position, rows.c.conflict_id)
                               .offset(offset).limit(limit)):
        if row.kind == 0:
            items.append({**_work_details(row), "status": row.status, **row.error})
        else:
            items.append(dict(provider=row.source, reason=row.reason, conflict_id=row.conflict_id,
                              game_id=row.game_id, resolved_at=row.resolved_at))
    return dict(items=items, offset=offset, limit=limit, total=total,
                next_offset=offset + len(items) if offset + len(items) < total else None)


def quota_view(session):
    now = db_now(session)
    period = session.scalar(select(ProviderQuotaPeriod).where(
        ProviderQuotaPeriod.provider == "cfbd", ProviderQuotaPeriod.is_current))
    if period is not None and period.resets_at is not None and period.resets_at <= now:
        period = None
    reserve = Settings().college_refresh_reserve_calls
    allowance = min(period.allowance, CFBD_FREE_CALLS) if period else CFBD_FREE_CALLS
    fraction = max(period.reserve_fraction, Decimal("0.1")) if period else Decimal("0.1")
    limit = int(allowance * (1 - fraction))
    used, reserved = (period.used, period.reserved) if period else (0, 0)
    remaining = limit - reserve - used - reserved
    if period and period.reported_remaining is not None:
        remaining = min(remaining, period.reported_remaining - reserved - (allowance - limit) - reserve)
    return dict(provider="cbbd", shared_with=["cfbd"], used=used, reserved=reserved, local_limit=limit,
                protected_for_refresh=reserve, backfill_remaining=max(remaining, 0),
                resets_at=(period.resets_at if period else None) or _next_month(now),
                retry_at=period.retry_at if period and period.retry_at and period.retry_at > now else None)


def season_coverage(session, latest_job_id):
    game = Game
    linked = union(select(game.season, game.home_team_id.label("team_id")).where(
        game.league == LEAGUE, game.home_team_id.is_not(None)),
        select(game.season, game.away_team_id.label("team_id")).where(
            game.league == LEAGUE, game.away_team_id.is_not(None))).subquery()
    linked_counts = dict(session.execute(select(linked.c.season, func.count()).group_by(linked.c.season)).all())
    stats = [(select(model.game_id).where(model.game_id == game.id, model.stats.is_not(None)).exists())
             for model in (TeamGameStat, PlayerGameStat)]
    lines = select(HistoricalLine.id).where(HistoricalLine.game_id == game.id).exists()
    final = and_(game.status == "completed", game.home_score.is_not(None), game.away_score.is_not(None),
                 game.home_score != game.away_score)
    metrics = ("games", "final_scores", "games_with_linked_teams", "team_box_scores", "player_box_scores", "lines")
    seasons = {}

    def entry(season):
        return seasons.setdefault(season, dict(
            season=season, expected_games=None, linked_teams=linked_counts.get(season, 0),
            **dict.fromkeys(metrics, 0), partition_counts={}, pending_partitions=0, gaps={}, sources={}))

    def source_entry(row, source):
        return row["sources"].setdefault(source, {"partition_counts": {}, "pending_partitions": 0, "gaps": {}})

    pairs = table("basketball_fixture_pairs", column("source_id"), column("canonical_id"), column("status"))
    canonical = func.coalesce(pairs.c.canonical_id, game.id)
    def count_games(condition=None):
        count = func.count(canonical.distinct())
        return count if condition is None else count.filter(condition)

    for season, *counts in session.execute(select(
        game.season, count_games(), count_games(final),
        count_games(and_(game.home_team_id.is_not(None), game.away_team_id.is_not(None))),
        *(count_games(condition) for condition in (*stats, lines)),
    ).outerjoin(pairs, and_(pairs.c.source_id == game.id, pairs.c.status == "verified"))
        .where(game.league == LEAGUE).group_by(game.season)):
        entry(season).update(zip(metrics, counts, strict=True))
    part = HistoricalSyncPartition
    for season, source, status, gaps, reason in session.execute(select(
        part.season, part.source, part.status, part.gaps, part.error["reason"].as_string(),
    ).where(part.league == LEAGUE)):
        row = entry(season)
        sources = source_entry(row, source)
        for summary in (row, sources):
            counts = summary["partition_counts"]
            counts[status] = counts.get(status, 0) + 1
            combined = Counter(summary["gaps"]) + Counter(gaps or {})
            if reason is not None and (reason != "source_gaps" or not gaps):
                combined[reason] += 1
            summary["gaps"] = dict(combined)
    if latest_job_id is not None:
        work = HistoricalSyncWork
        for season, source, count in session.execute(select(
            work.season, work.source, func.count(),
        ).where(work.run_id == latest_job_id, work.status == "pending", work.season.is_not(None))
            .group_by(work.season, work.source)):
            row = entry(season)
            row["pending_partitions"] += count
            source_entry(row, source)["pending_partitions"] = count
    return sorted(seasons.values(), key=lambda row: row["season"], reverse=True)


@router.get("/coverage/{season}/elo")
def season_elo_coverage(season: int, session: DatabaseSession):
    snapshot = load_elo_snapshot(session, start_season=season, end_season=season,
                                 cutoff=db_now(session), include_market=False)
    return {"eligible": len(snapshot.games), "excluded": dict(snapshot.skipped)}


@router.get("/coverage")
def coverage(session: DatabaseSession, league: str = LEAGUE):
    require_league(league)
    job = HistoricalSyncRun
    jobs = select(job).where(job.league == league).order_by(job.created_at.desc(), job.id.desc())
    latest = session.scalar(jobs.limit(1))
    active = session.scalar(jobs.where(job.status.in_(ACTIVE)).limit(1))
    last_success = session.scalar(select(func.max(job.finished_at)).where(
        job.league == league, job.status == "complete"))
    seasons = season_coverage(session, latest.id if latest else None)
    totals = {key: sum(row[key] for row in seasons) for key in (
        "games", "final_scores", "games_with_linked_teams", "team_box_scores", "player_box_scores", "lines")}
    totals["seasons"] = sum(row["games"] > 0 for row in seasons)
    totals["expected_games"] = None
    return dict(league=league, active_job_id=active.id if active else None, latest_job_id=latest.id if latest else None,
                latest_status=latest.status if latest else None, last_success_at=last_success,
                source_quota=quota_view(session), totals=totals, seasons=seasons)
