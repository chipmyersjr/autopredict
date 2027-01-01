"""Discover and read SportsDataverse's published ESPN MBB season files."""

import csv
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import gzip
import io
from itertools import islice
import re
from tempfile import TemporaryFile
import zlib

import httpx


RELEASES = "https://api.github.com/repos/sportsdataverse/sportsdataverse-data/releases"
DOWNLOADS = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download"
ESPN_TAG = "espn_mens_college_basketball_"
# In dependency order. Each feed discovers its own published ending years.
# https://github.com/sportsdataverse/hoopR-mbb-data/tree/main/docs/datasets
DATASETS = {
    "team_crosswalk": ("mbb_crosswalk", "mbb_team_crosswalk"),
    "player_core": (ESPN_TAG + "player_core", "player_core"),
    "schedule": (ESPN_TAG + "schedules", "mbb_schedule"),
    "team_box": (ESPN_TAG + "team_boxscores", "team_box"),
    "player_box": (ESPN_TAG + "player_boxscores", "player_box"),
    "standings": (ESPN_TAG + "standings", "standings"),
    "rosters": (ESPN_TAG + "rosters", "rosters"),
    "game_rosters": (ESPN_TAG + "game_rosters", "game_rosters"),
    "player_season_stats": (ESPN_TAG + "player_season_stats", "player_season_stats"),
    "team_season_stats": (ESPN_TAG + "team_season_stats", "team_season_stats"),
    "pbp": (ESPN_TAG + "pbp", "play_by_play"),
    "shots": (ESPN_TAG + "shots", "shots"),
}
FORMAT_PRIORITY = {"parquet": 0, "csv.gz": 1, "csv": 2, "rds": 3}
MAX_ASSET_BYTES = 512 * 1024 * 1024
CHUNK_BYTES = 128 * 1024


class HoopRAssetError(Exception):
    """Fixed provider failure reason safe to persist and return."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class HoopRAsset:
    dataset: str
    season: int
    name: str
    format: str
    size: int
    digest: str | None = None

    @property
    def url(self):
        tag, _ = DATASETS[self.dataset]
        return f"{DOWNLOADS}/{tag}/{self.name}"


def discover_hoopr_assets(client: httpx.Client, *, on_error=None) -> list[HoopRAsset]:
    """Read release asset inventories, including releases spanning multiple pages."""
    inventories = {}
    selected = []
    for dataset, (tag, stem) in DATASETS.items():
        if tag not in inventories:
            try:
                inventories[tag] = _release_assets(client, tag)
            except HoopRAssetError as error:
                if on_error is None:
                    raise
                on_error(error)
                inventories[tag] = []
        by_season = {}
        pattern = re.compile(rf"{stem}_([1-9][0-9]{{3}})\.(parquet|csv\.gz|csv|rds)")
        for item in inventories[tag]:
            if not isinstance(item, dict):
                raise HoopRAssetError("invalid_manifest")
            match = pattern.fullmatch(str(item.get("name", "")))
            if not match or item.get("state", "uploaded") != "uploaded":
                continue
            season, fmt = int(match[1]), match[2]
            size, digest = item.get("size"), item.get("digest")
            if type(size) is not int or size < 0:
                raise HoopRAssetError("invalid_manifest")
            if digest is not None and not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", str(digest)):
                raise HoopRAssetError("invalid_manifest_digest")
            asset = HoopRAsset(dataset, season, match[0], fmt, size, digest[7:].lower() if digest else None)
            previous = by_season.get(season)
            if previous is None or FORMAT_PRIORITY[fmt] < FORMAT_PRIORITY[previous.format]:
                by_season[season] = asset
        selected.extend(by_season.values())
    priority = {dataset: index for index, dataset in enumerate(DATASETS)}
    return sorted(selected, key=lambda asset: (-asset.season, priority[asset.dataset]))


def _release_assets(client, tag):
    try:
        response = client.get(f"{RELEASES}/tags/{tag}")
        if response.status_code == 404:
            return []
        response.raise_for_status()
        release = response.json()
        release_id = release["id"]
        if type(release_id) is not int or release_id <= 0:
            raise ValueError
        items = []
        for page in range(1, 21):
            response = client.get(f"{RELEASES}/{release_id}/assets", params={"per_page": 100, "page": page})
            response.raise_for_status()
            batch = response.json()
            if not isinstance(batch, list) or len(batch) > 100:
                raise ValueError
            items.extend(batch)
            if len(batch) < 100 and "next" not in response.links:
                return items
    except httpx.HTTPError:
        raise HoopRAssetError("manifest_fetch_failed") from None
    except (KeyError, TypeError, ValueError):
        raise HoopRAssetError("invalid_manifest") from None
    raise HoopRAssetError("manifest_page_limit")


@contextmanager
def download_hoopr_asset(client, asset, *, validators=None, check_progress=None):
    """Spool one bounded asset and verify bytes before exposing it to the importer."""
    if asset.format not in {"parquet", "csv", "csv.gz"}:
        raise HoopRAssetError("unsupported_asset_format")
    if asset.size > MAX_ASSET_BYTES:
        raise HoopRAssetError("asset_too_large")
    headers = {"Accept-Encoding": "identity", **(validators or {})}
    with TemporaryFile() as file:
        unchanged = False
        try:
            with client.stream("GET", asset.url, headers=headers, follow_redirects=True) as response:
                if response.status_code == 304 and validators:
                    unchanged = True
                else:
                    response.raise_for_status()
                    if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                        raise HoopRAssetError("invalid_asset_response")
                    size, digest = 0, sha256()
                    for chunk in response.iter_bytes(CHUNK_BYTES):
                        if check_progress is not None:
                            check_progress()
                        size += len(chunk)
                        if size > MAX_ASSET_BYTES or size > asset.size:
                            raise HoopRAssetError("asset_size_mismatch")
                        digest.update(chunk)
                        file.write(chunk)
                    checksum = digest.hexdigest()
                    if size != asset.size:
                        raise HoopRAssetError("asset_size_mismatch")
                    if asset.digest is not None and asset.digest != checksum:
                        raise HoopRAssetError("asset_hash_mismatch")
                    etag = response.headers.get("etag")
                    modified = response.headers.get("last-modified")
        except httpx.HTTPError:
            raise HoopRAssetError("asset_fetch_failed") from None
        if unchanged:
            yield None
        else:
            file.seek(0)
            yield file, checksum, etag, modified


def asset_batches(file, fmt, batch_size, *, identity_columns=()):
    """Read one batch at a time, with bounded archive expansion for CSV."""
    file.seek(0)
    if fmt == "parquet":
        from pyarrow import ArrowException
        from pyarrow.parquet import ParquetFile

        try:
            with ParquetFile(file, page_checksum_verification=True) as parquet:
                _validate_columns(parquet.schema_arrow.names, identity_columns)
                for batch in parquet.iter_batches(batch_size=batch_size, use_threads=False):
                    yield batch.to_pylist()
        except (ArrowException, OSError, ValueError, OverflowError):
            raise HoopRAssetError("invalid_asset_data") from None
        return
    try:
        stream = gzip.GzipFile(fileobj=file) if fmt == "csv.gz" else file
        wrapper = io.TextIOWrapper(stream, encoding="utf-8-sig", newline="")
        try:
            reader = csv.DictReader(_bounded_lines(wrapper), strict=True)
            _validate_columns(reader.fieldnames, identity_columns)
            while batch := list(islice(reader, batch_size)):
                if any(None in row or None in row.values() for row in batch):
                    raise HoopRAssetError("invalid_asset_data")
                yield batch
        finally:
            wrapper.detach()
            if stream is not file:
                stream.close()
    except (csv.Error, EOFError, OSError, UnicodeError, zlib.error):
        raise HoopRAssetError("invalid_asset_data") from None


def _validate_columns(columns, identity_columns):
    if not columns or len(set(columns)) != len(columns):
        raise HoopRAssetError("invalid_asset_data")
    if identity_columns and not set(identity_columns).intersection(columns):
        raise HoopRAssetError("invalid_asset_schema")


def _bounded_lines(stream):
    total = 0
    while line := stream.readline(CHUNK_BYTES):
        total += len(line)
        if len(line) >= CHUNK_BYTES or total > MAX_ASSET_BYTES:
            raise HoopRAssetError("asset_too_large")
        yield line
