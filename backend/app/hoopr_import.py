"""Replay a discovered hoopR season asset with durable batch checkpoints."""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select

from app.historical_identity import lock_basketball_identity
from app.hoopr_assets import HoopRAssetError, asset_batches, discover_hoopr_assets, download_hoopr_asset
from app.hoopr_records import LEAGUE, SOURCE, apply_hoopr_row
from app.models import HistoricalSyncPartition, HistoricalSyncRun


IDENTITY_COLUMNS = {
    "team_crosswalk": ("espn_team_id",),
    "player_core": ("athlete_id", "player_id"),
    "schedule": ("game_id", "id"),
    "standings": ("team_id",),
    "rosters": ("team_id", "athlete_id"),
    "player_season_stats": ("athlete_id",),
    "team_season_stats": ("team_id",),
}


@dataclass(frozen=True)
class ImportOutcome:
    partition_id: UUID
    status: str
    counts: dict[str, int]
    gaps: dict[str, int]
    unchanged: bool = False
    reason: str | None = None


class HoopRImporter:
    """The transaction factory supplies a fresh write transaction for each batch.

    A job runner can supply its own generation-fenced transaction context. File
    I/O and decoding are outside transactions. Each commit includes the source
    row offset and the corresponding canonical writes.
    """

    def __init__(self, transaction, client, *, batch_size=500, clock=lambda: datetime.now(UTC),
                 check_progress=None):
        if not 1 <= batch_size <= 1000:
            raise ValueError("invalid_batch_size")
        self.transaction, self.client, self.batch_size, self.clock = transaction, client, batch_size, clock
        self.check_progress = check_progress

    def discover(self):
        return discover_hoopr_assets(self.client)

    def _partition(self, session, asset, run_id):
        lock_basketball_identity(session)
        run = session.get(HistoricalSyncRun, run_id)
        if run is None or run.league != LEAGUE:
            raise ValueError("invalid_historical_run")
        partition = session.scalar(select(HistoricalSyncPartition).where(
            HistoricalSyncPartition.league == LEAGUE, HistoricalSyncPartition.source == SOURCE,
            HistoricalSyncPartition.dataset == asset.dataset, HistoricalSyncPartition.season == asset.season,
            HistoricalSyncPartition.slice_key == "season",
        ).with_for_update())
        if partition is None:
            partition = HistoricalSyncPartition(league=LEAGUE, source=SOURCE, dataset=asset.dataset,
                                                season=asset.season, slice_key="season")
            session.add(partition)
            session.flush()
        return partition

    def import_asset(self, asset, run_id, *, mutable=True, on_outcome=None, on_batch=None):
        """Import an asset selected by discover(). Missing source rows are retained as gaps."""
        with self.transaction() as session:
            partition = self._partition(session, asset, run_id)
            checkpoint = partition.checkpoint or {}
            published_hash = partition.asset_hash
            gap_counts = partition.gaps or {}
            # A later schedule or crosswalk can resolve these without the
            # dependent asset changing. Re-read that asset on the next pass.
            reusable = checkpoint.get("finished") and not (
                gap_counts.get("unresolved_dependency") or gap_counts.get("unresolved_game")
            )
            same_asset = checkpoint.get("asset") == asset.name and checkpoint.get("size") == asset.size
            if (not mutable and reusable and same_asset and asset.digest and asset.digest == published_hash
                    and partition.status in {"complete", "partial"}):
                return self._report(session, partition, on_outcome, unchanged=True)
            validators = {}
            if reusable and same_asset and published_hash and asset.digest in (None, published_hash):
                if partition.etag:
                    validators["If-None-Match"] = partition.etag
                elif partition.last_modified:
                    validators["If-Modified-Since"] = partition.last_modified
            expected = (partition.status, partition.last_attempt_at, checkpoint)

        fetched_at = self.clock()
        attempt = uuid4().hex
        try:
            with download_hoopr_asset(self.client, asset, validators=validators,
                                      check_progress=self.check_progress) as download:
                if download is None:
                    return self._reuse(asset, run_id, expected, fetched_at, on_outcome=on_outcome)
                file, digest, etag, modified = download
                if reusable and same_asset and digest == published_hash:
                    return self._reuse(asset, run_id, expected, fetched_at, headers=(etag, modified),
                                       on_outcome=on_outcome)
                # Validate structure through EOF before changing a partition.
                # Then decode again, one bounded batch at a time, for persistence.
                identity_columns = IDENTITY_COLUMNS.get(asset.dataset, ("game_id",))
                total_rows = 0
                for batch in asset_batches(file, asset.format, self.batch_size, identity_columns=identity_columns):
                    if self.check_progress is not None:
                        self.check_progress()
                    total_rows += len(batch)
                resume = same_asset and digest == published_hash and not checkpoint.get("finished")
                offset = checkpoint.get("row", 0) if resume else 0
                self._begin(asset, run_id, expected, fetched_at, attempt, digest, etag, modified, offset, on_batch)
                return self._apply(file, asset, run_id, fetched_at, attempt, offset, total_rows, on_outcome, on_batch)
        except HoopRAssetError as error:
            with self.transaction() as session:
                partition = self._partition(session, asset, run_id)
                if (partition.checkpoint or {}).get("attempt") != attempt:
                    self._check_snapshot(partition, expected)
                partition.status = "failed"
                partition.error = {"reason": error.reason}
                partition.last_attempt_at, partition.last_run_id = fetched_at, run_id
                return self._report(session, partition, on_outcome, reason=error.reason)

    @staticmethod
    def _check_snapshot(partition, expected):
        current = (partition.status, partition.last_attempt_at, partition.checkpoint or {})
        if current != expected:
            raise RuntimeError("historical_partition_changed")

    @staticmethod
    def _outcome(partition, *, unchanged=False, reason=None):
        return ImportOutcome(partition.id, partition.status, partition.counts, partition.gaps or {},
                             unchanged=unchanged, reason=reason)

    def _report(self, session, partition, on_outcome, **options):
        outcome = self._outcome(partition, **options)
        if on_outcome is not None:
            on_outcome(session, outcome, partition.checkpoint)
        return outcome

    def _reuse(self, asset, run_id, expected, fetched_at, *, headers=None, on_outcome=None):
        with self.transaction() as session:
            partition = self._partition(session, asset, run_id)
            self._check_snapshot(partition, expected)
            if partition.status == "failed":
                partition.status = "partial" if partition.gaps else "complete"
                partition.error = None
                partition.last_attempt_at, partition.last_run_id = fetched_at, run_id
            if headers is not None:
                partition.etag, partition.last_modified = headers
            return self._report(session, partition, on_outcome, unchanged=True)

    def _begin(self, asset, run_id, expected, fetched_at, attempt, digest, etag, modified, offset, on_batch):
        with self.transaction() as session:
            partition = self._partition(session, asset, run_id)
            self._check_snapshot(partition, expected)
            partition.status, partition.error = "running", None
            partition.last_attempt_at, partition.last_run_id = fetched_at, run_id
            partition.asset_hash, partition.etag, partition.last_modified = digest, etag, modified
            partition.checkpoint = {"asset": asset.name, "size": asset.size, "row": offset, "attempt": attempt}
            if offset == 0:
                partition.counts, partition.gaps = {"rows": 0, "applied": 0}, None
            if on_batch is not None:
                on_batch(session, partition)

    def _apply(self, file, asset, run_id, fetched_at, attempt, offset, total_rows, on_outcome, on_batch):
        row = 0
        for batch in asset_batches(file, asset.format, self.batch_size):
            end = row + len(batch)
            if end > offset:
                with self.transaction() as session:
                    partition = self._partition(session, asset, run_id)
                    self._check_attempt(partition, attempt, max(row, offset))
                    gaps = Counter(partition.gaps or {})
                    counts = Counter(partition.counts)
                    for record in batch[max(0, offset - row):]:
                        gap = apply_hoopr_row(session, asset, record, run_id, fetched_at)
                        counts["rows"] += 1
                        if gap:
                            gaps[gap] += 1
                        else:
                            counts["applied"] += 1
                    partition.counts, partition.gaps = dict(counts), dict(gaps) or None
                    partition.checkpoint = {**partition.checkpoint, "row": end}
                    if on_batch is not None:
                        on_batch(session, partition)
            row = end
        with self.transaction() as session:
            partition = self._partition(session, asset, run_id)
            self._check_attempt(partition, attempt, total_rows)
            if total_rows == 0:
                partition.counts = {"rows": 0, "applied": 0}
                partition.gaps = {"empty_asset": 1}
            partition.checkpoint = {key: value for key, value in partition.checkpoint.items() if key != "attempt"}
            partition.checkpoint = {**partition.checkpoint, "finished": True}
            partition.status = "partial" if partition.gaps else "complete"
            return self._report(session, partition, on_outcome)

    @staticmethod
    def _check_attempt(partition, attempt, offset):
        if (partition.status != "running" or partition.checkpoint.get("attempt") != attempt
                or partition.checkpoint.get("row") != offset):
            raise RuntimeError("historical_partition_changed")
