"""Plan and execute manual historical sync in the durable worker."""

import asyncio
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
import logging
from time import monotonic

import httpx
from sqlalchemy import DateTime, cast, func, insert, select

from app.cbbd import CBBDAdapter, CBBDError, MAX_SLICE
from app.cbbd_history import apply_row, normalized_rows
from app.historical_identity import lock_basketball_identity
from app.historical_jobs import HistoricalOwner, LEAGUE, db_now, finish
from app.hoopr_assets import DATASETS, HoopRAsset, HoopRAssetError, discover_hoopr_assets
from app.hoopr_import import HoopRImporter
from app.hoopr_records import _hash, _json_value
from app.ingress import ProviderClients
from app.models import (Game, HistoricalLine, HistoricalSyncPartition, HistoricalSyncRun, HistoricalSyncWork,
                        PlayerGameStat, ProviderGameLink, TeamGameStat)
from app.monitor import Operation
from app.refresh_admission import OwnershipLost


log = logging.getLogger(__name__)
FIRST_SEASON = {"games": 1949, "lines": 2013, "team_stats": 2003, "player_stats": 2003}
PRIORITY = {dataset: index for index, dataset in enumerate((
    "team_crosswalk", "player_core", "schedule", "games", "lines",
    "team_box", "player_box", "team_stats", "player_stats",
    *(name for name in DATASETS if name not in {"team_crosswalk", "player_core", "schedule", "team_box", "player_box"}),
))}
PROVIDER_PAUSES = {"provider_budget", "provider_rate_limit"}
PROVIDER_STOPS = PROVIDER_PAUSES | {
    "missing_credentials", "rejected_credentials", "provider_failure", "deadline_exceeded",
}
DISCOVERY = dict(source="hoopr", dataset="discovery", season=None, slice_key="manifest", spec={})


def ending_season(now):
    return now.year + (now.month >= 7)


def plan_work(assets, now):
    items = [dict(source="hoopr", dataset=asset.dataset, season=asset.season,
                  slice_key="season", spec=asdict(asset)) for asset in assets]
    for season in range(ending_season(now), min(FIRST_SEASON.values()) - 1, -1):
        start = datetime(season - 1, 7, 1, tzinfo=UTC)
        end = datetime(season, 7, 1, tzinfo=UTC)
        while start < end and start <= now:
            stop = min(start + MAX_SLICE, end)
            for dataset, first in FIRST_SEASON.items():
                if season >= first:
                    items.append(dict(source="cbbd", dataset=dataset, season=season,
                                      slice_key=start.date().isoformat(),
                                      spec={"start": start.isoformat(), "end": stop.isoformat()}))
            start = stop
    return sorted(items, key=lambda item: (
        -item["season"], PRIORITY[item["dataset"]], item["slice_key"]))


def _problem(source, reason, *, message=None, **fields):
    return dict(provider=source, reason=reason, message=message or "Historical source coverage is incomplete.",
                **{key: value for key, value in fields.items() if value is not None})


def _completed(work, status, *, counts=None, problem=None):
    work.status, work.counts, work.error = status, counts or {}, problem


def _discover(owner, client):
    with owner.transaction() as session:
        manifest = session.get(HistoricalSyncWork, (owner.run_id, 0))
        if manifest is not None and manifest.status != "running":
            return
        if manifest is None:
            session.add(HistoricalSyncWork(run_id=owner.run_id, position=0, **DISCOVERY, status="running"))
    failures = []
    try:
        assets = discover_hoopr_assets(client, on_error=failures.append)
    except HoopRAssetError as error:
        failures.append(error)
        assets = []
    with owner.transaction() as session:
        items = plan_work(assets, db_now(session))
        manifest = session.get(HistoricalSyncWork, (owner.run_id, 0))
        status = ("partial" if assets else "failed") if failures else ("complete" if assets else "partial")
        problem = None
        if failures:
            problem = _problem("hoopr", failures[0].reason, affected_releases=len(failures))
        elif not assets:
            problem = _problem("hoopr", "no_published_assets")
        _completed(manifest, status, problem=problem)
        rows = [dict(run_id=owner.run_id, position=index, **item) for index, item in enumerate(items, 1)]
        for start in range(0, len(rows), 500):
            session.execute(insert(HistoricalSyncWork), rows[start:start + 500])


def _next(owner):
    with owner.transaction() as session:
        blocked = select(HistoricalSyncWork.source).where(
            HistoricalSyncWork.run_id == owner.run_id,
            HistoricalSyncWork.error["reason"].as_string().in_(PROVIDER_STOPS))
        work = session.scalar(select(HistoricalSyncWork).where(
            HistoricalSyncWork.run_id == owner.run_id, HistoricalSyncWork.status.in_(["pending", "running"]),
            HistoricalSyncWork.source.not_in(blocked),
        ).order_by(HistoricalSyncWork.position).limit(1))
        if work is None:
            return None
        work.status = "running"
        session.flush()
        session.expunge(work)
        return work


def _bulk(owner, work, importer, mutable):
    def report(session, outcome, checkpoint):
        problem = None
        if outcome.reason or outcome.gaps:
            problem = _problem("hoopr", outcome.reason or "source_gaps", gaps=outcome.gaps)
        item = session.get(HistoricalSyncWork, (owner.run_id, work.position))
        item.checkpoint = _visible_checkpoint(checkpoint)
        _completed(item, outcome.status, counts={**outcome.counts, "unchanged": int(outcome.unchanged)},
                   problem=problem)

    def batch(session, partition):
        _snapshot(session, work, partition)

    importer.import_asset(HoopRAsset(**work.spec), owner.run_id, mutable=mutable, on_outcome=report, on_batch=batch)


def _visible_checkpoint(saved):
    return {key: saved[key] for key in ("row", "through", "offset", "finished") if key in (saved or {})}


def _snapshot(session, work, part):
    item = session.get(HistoricalSyncWork, (work.run_id, work.position))
    item.checkpoint = _visible_checkpoint(part.checkpoint)
    item.counts = dict(Counter(part.counts) + Counter((part.checkpoint or {}).get("slice_counts", {})))
    return item


def _has_enrichment_gap(session, work, start, end, *, mutable):
    link = ProviderGameLink
    tip = func.coalesce(link.source_kickoff, cast(link.source_game_date, DateTime(timezone=True)))
    game_ids = select(link.game_id).join(Game, Game.id == link.game_id).where(
        link.league == LEAGUE, link.provider == "cbbd", link.season == work.season, tip >= start, tip < end,
        Game.status == "completed")
    if work.dataset == "lines":
        if not mutable:
            has_line = select(HistoricalLine.id).where(HistoricalLine.game_id == Game.id).exists()
            game_ids = game_ids.where(~has_line)
    else:
        model = TeamGameStat if work.dataset == "team_stats" else PlayerGameStat
        count = select(func.count()).where(model.game_id == Game.id, model.stats.is_not(None)).correlate(Game)
        game_ids = game_ids.where(count.scalar_subquery() < (2 if work.dataset == "team_stats" else 1))
    return bool(session.scalar(select(game_ids.exists())))


def _partition(session, work, *, create=True):
    partition = session.scalar(select(HistoricalSyncPartition).where(
        HistoricalSyncPartition.league == LEAGUE, HistoricalSyncPartition.source == work.source,
        HistoricalSyncPartition.dataset == work.dataset, HistoricalSyncPartition.season == work.season,
        HistoricalSyncPartition.slice_key == work.slice_key).with_for_update())
    if partition is None and create:
        partition = HistoricalSyncPartition(league=LEAGUE, source=work.source, dataset=work.dataset,
                                            season=work.season, slice_key=work.slice_key)
        session.add(partition)
        session.flush()
    return partition


def _batch(owner, work, start, stop, rows):
    try:
        digest = _hash(_json_value(rows))
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise CBBDError("invalid_response") from None
    entries = normalized_rows(work.dataset, rows)
    # Commit bounded chunks within each capped HTTP response. The digest and
    # offset let a reclaimed owner resume the same response safely.
    with owner.transaction() as session:
        checkpoint = _partition(session, work).checkpoint
    offset = checkpoint.get("offset", 0) if checkpoint.get("digest") == digest and (
        checkpoint.get("slice_end") == stop.isoformat()) else 0
    batch_size = 10 if work.dataset == "player_stats" else 100
    for left in range(offset, max(len(entries), 1), batch_size):
        with owner.transaction() as session:
            lock_basketball_identity(session)
            part = _partition(session, work)
            fetched = part.last_attempt_at
            right = min(left + batch_size, len(entries))
            local_counts = Counter(part.checkpoint.get("slice_counts", {})) if left else Counter()
            local_gaps = Counter(part.checkpoint.get("slice_gaps", {})) if left else Counter()
            for row in entries[left:right]:
                reason = apply_row(session, work.dataset, work.season, row, owner.run_id, fetched)
                local_counts["rows"] += 1
                if reason:
                    local_gaps[reason] += 1
                else:
                    local_counts["applied"] += 1
            if right == len(entries):
                part.counts = dict(Counter(part.counts) + local_counts)
                part.gaps = dict(Counter(part.gaps or {}) + local_gaps) or None
                part.checkpoint = {"through": stop.isoformat()}
            else:
                part.checkpoint = {"through": start.isoformat(), "slice_end": stop.isoformat(),
                                   "digest": digest, "offset": right,
                                   "slice_counts": dict(local_counts), "slice_gaps": dict(local_gaps)}
            _snapshot(session, work, part)


async def _college(owner, work, adapter, mutable):
    start, end = (datetime.fromisoformat(work.spec[key]) for key in ("start", "end"))
    with owner.transaction() as session:
        item = session.get(HistoricalSyncWork, (owner.run_id, work.position))
        part = _partition(session, work, create=False)
        saved = (part.checkpoint or {}) if part is not None else {}
        reusable_gap = part is not None and part.status == "partial" and set(part.gaps or {}) <= {
            "empty_source_slice", "missing_lines",
        }
        if not mutable and saved.get("finished") and (part.status == "complete" or reusable_gap):
            item.checkpoint = _visible_checkpoint(saved)
            _completed(item, part.status, counts={**part.counts, "unchanged": 1}, problem=part.error)
            return
        if work.dataset != "games" and not saved.get("through") and adapter.clients.cbbd_configured:
            if not _has_enrichment_gap(session, work, start, end, mutable=mutable):
                _completed(item, "complete", counts={"skipped": 1})
                return
        if part is None:
            part = _partition(session, work)
        if saved.get("finished"):
            part.checkpoint, part.counts, part.gaps = {}, {}, None
        else:
            part.checkpoint = saved
        through = part.checkpoint.get("through")
        part.status, part.error = "running", None
        part.last_run_id, part.last_attempt_at = owner.run_id, db_now(session)
        _snapshot(session, work, part)
    cursor = datetime.fromisoformat(through) if through else start
    problem = None
    try:
        async with asyncio.timeout(90):
            if cursor < end:
                async for stop, rows in adapter.dated_slices(work.dataset, cursor, end, season=work.season):
                    _batch(owner, work, cursor, stop, rows)
                    cursor = stop
    except TimeoutError:
        problem = CBBDError("deadline_exceeded")
    except CBBDError as error:
        problem = error
    with owner.transaction() as session:
        part = _partition(session, work)
        if problem:
            status = "quota_paused" if problem.reason in PROVIDER_PAUSES else "failed"
            part.error = _problem("cbbd", problem.reason, message=problem.message,
                                  required_env=problem.required_env,
                                  retry_at=problem.retry_at.isoformat() if problem.retry_at else None)
        else:
            if not part.counts.get("rows"):
                part.gaps = {"empty_source_slice": 1}
            part.checkpoint = {**part.checkpoint, "finished": True}
            # A date range with zero published games is a known observation.
            # It does not establish a denominator or a failed fetch.
            status = "partial" if part.gaps and (work.dataset != "games" or part.counts.get("rows")) else "complete"
            part.error = _problem("cbbd", "source_gaps", gaps=part.gaps) if status == "partial" else None
        part.status = status
        item = _snapshot(session, work, part)
        _completed(item, status, counts=item.counts, problem=part.error)


def _finish_plan(owner):
    with owner.transaction() as session:
        work = HistoricalSyncWork
        counts = dict(session.execute(select(work.status, func.count()).where(
            work.run_id == owner.run_id, work.position > 0).group_by(work.status)).all())
        manifest = session.get(work, (owner.run_id, 0))
        if counts.get("quota_paused"):
            status = "quota_paused"
        elif manifest.status == "complete" and set(counts) <= {"complete"}:
            status = "complete"
        elif counts.get("partial") or session.scalar(select(work.position).where(
                work.run_id == owner.run_id, work.position > 0, work.status == "complete",
                work.counts["skipped"].as_integer().is_(None)).limit(1)) is not None:
            status = "partial"
        else:
            status = "failed"
        primary = session.scalar(select(work.error).where(
            work.run_id == owner.run_id, work.error.is_not(None)).order_by(
                work.error["reason"].as_string().in_(PROVIDER_STOPS).desc().nulls_last(), work.position).limit(1))
        finish(session, session.get(HistoricalSyncRun, owner.run_id), db_now(session), status, error=primary)
    return status


async def _thread(function, *args):
    # Let shutdown fence the job before a background thread can commit again.
    job = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        try:
            args[0].release()
        except OwnershipLost:
            pass
        await asyncio.gather(job, return_exceptions=True)
        raise


async def process_claim(engine, claim, settings, *, bulk_transport=None, college_transport=None):
    owner = HistoricalOwner(engine, claim)
    checked_at = monotonic()
    observation = None

    def check_progress(*_):
        nonlocal checked_at
        if monotonic() - checked_at >= 5:
            with owner.transaction():
                checked_at = monotonic()

    try:
        with owner.transaction() as session:
            current = ending_season(db_now(session))
        observation = Operation("historical_sync_started", job_id=str(owner.run_id), league=LEAGUE,
                                start_status="running")
        # Bulk and CBBD use separate clients and credentials. The synchronous
        # bulk decoder runs off the worker event loop.
        with httpx.Client(transport=bulk_transport, timeout=10, trust_env=False,
                          event_hooks={"request": [check_progress]}) as public:
            await _thread(_discover, owner, public)
            importer = HoopRImporter(owner.transaction, public, batch_size=100, check_progress=check_progress)
            async with ProviderClients(settings, transport=college_transport, deadline=None) as clients:
                adapter = CBBDAdapter.for_backfill(
                    clients, engine, owner.run_id, transaction=owner.transaction)
                while (work := _next(owner)) is not None:
                    mutable = work.season >= current - 1
                    if work.source == "hoopr":
                        await _thread(_bulk, owner, work, importer, mutable)
                    else:
                        await _college(owner, work, adapter, mutable)
                    await asyncio.sleep(0)
        status = _finish_plan(owner)
    except OwnershipLost:
        pass
    except asyncio.CancelledError:
        try:
            owner.release()
        except OwnershipLost:
            pass
        raise
    except Exception as error:
        log.error("Historical sync %s failed (%s)", owner.run_id, type(error).__name__)
        try:
            with owner.transaction() as session:
                finish(session, session.get(HistoricalSyncRun, owner.run_id), db_now(session), "failed",
                       error=_problem("worker", "sync_failed", message="Historical sync failed. Retry the remaining work."))
        except OwnershipLost:
            pass
        else:
            if observation is not None:
                observation.finish("failed")
    else:
        observation.finish(status)
