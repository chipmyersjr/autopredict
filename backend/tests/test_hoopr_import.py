"""Keyless hoopR fixture replay, including atomic PostgreSQL checkpoints."""

from dataclasses import replace
from datetime import UTC, date, datetime
import gzip
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

import app.hoopr_import as importer_module
from app.hoopr_assets import (
    DATASETS, HoopRAsset, HoopRAssetError, asset_batches, discover_hoopr_assets, download_hoopr_asset,
)
from app.hoopr_import import HoopRImporter
from app.models import (
    Game, GameResultChange, HistoricalConflict, HistoricalRecord, HistoricalSyncPartition, HistoricalSyncRun,
    PlayerGameStat, ProviderGameLink, QuoteObservation, TeamGameStat, TeamSeason,
)


NOW = datetime(2026, 12, 30, tzinfo=UTC)
SCHEDULE = (
    b"game_id,season,game_date,game_date_time,time_valid,home_id,away_id,home_display_name,away_display_name,"
    b"venue_full_name,neutral_site,status_type_completed,home_score,away_score,updated_at\n"
    b"101,2027,2026-11-08,2026-11-09T01:00:00Z,true,10,20,North State,South State,Arena,true,true,83,70,"
    b"2026-11-09T03:00:00Z\n"
    b"102,2027,2026-11-10,2026-11-10T00:00:00Z,false,10,20,North State,South State,,false,true,,70,\n"
)


def asset_for(dataset, season, data, fmt="csv", *, digest=True):
    _, stem = DATASETS[dataset]
    return HoopRAsset(dataset, season, f"{stem}_{season}.{fmt}", fmt, len(data),
                      sha256(data).hexdigest() if digest else None)


def manifest_item(name):
    return {"name": name, "size": 30, "state": "uploaded", "digest": "sha256:" + "a" * 64}


def test_manifest_pagination_preference_and_dataset_specific_season_gaps():
    schedule_tag = DATASETS["schedule"][0]
    player_tag = DATASETS["player_box"][0]
    pbp_tag = DATASETS["pbp"][0]
    releases = {schedule_tag: 20, player_tag: 21, pbp_tag: 22}

    def handle(request):
        path = request.url.path
        if "/tags/" in path:
            release_id = releases.get(path.split("/")[-1])
            return httpx.Response(200, json={"id": release_id}) if release_id else httpx.Response(404)
        release_id = int(path.split("/")[-2])
        if release_id == 20 and request.url.params["page"] == "1":
            items = [manifest_item("mbb_schedule_2002.csv"), manifest_item("mbb_schedule_2027.csv")]
            return httpx.Response(200, json=items + [manifest_item("ignore")] * 98)
        if release_id == 20:
            names = ["mbb_schedule_2002.parquet", "mbb_schedule_master.parquet"]
        elif release_id == 21:
            names = ["player_box_2003.csv.gz", "player_box_2027.parquet"]
        else:
            names = ["play_by_play_2003.parquet", "play_by_play_2006.rds"]
        return httpx.Response(200, json=[manifest_item(item) for item in names])

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        assets = discover_hoopr_assets(client)
    assert [(asset.dataset, asset.season, asset.format) for asset in assets] == [
        ("schedule", 2027, "csv"), ("player_box", 2027, "parquet"), ("pbp", 2006, "rds"),
        ("player_box", 2003, "csv.gz"), ("pbp", 2003, "parquet"), ("schedule", 2002, "parquet"),
    ]
    assert assets[-1].digest == "a" * 64
    assert assets[0].url.endswith(f"/{schedule_tag}/mbb_schedule_2027.csv")


def test_streamed_csv_conditional_fetch_and_manifest_mismatch():
    body = gzip.compress(b"game_id,points\n7,4\n8,9\n")
    asset = asset_for("team_box", 2027, body, "csv.gz")
    seen = []

    def handle(request):
        seen.append(request)
        assert request.headers["accept-encoding"] == "identity"
        if request.headers.get("if-modified-since"):
            return httpx.Response(304)
        return httpx.Response(200, content=body, headers={"ETag": '"fixture"'})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        with download_hoopr_asset(client, asset) as (file, digest, etag, _):
            assert digest == asset.digest and etag == '"fixture"'
            expected = [[{"game_id": "7", "points": "4"}], [{"game_id": "8", "points": "9"}]]
            assert list(asset_batches(file, "csv.gz", 1)) == expected
            assert list(asset_batches(file, "csv.gz", 1)) == expected
        with download_hoopr_asset(client, asset, validators={"If-Modified-Since": "fixture-date"}) as unchanged:
            assert unchanged is None
        with pytest.raises(HoopRAssetError, match="asset_hash_mismatch"), download_hoopr_asset(
            client, replace(asset, digest="a" * 64),
        ):
            pytest.fail("unverified content reached the importer")
        with pytest.raises(HoopRAssetError, match="asset_size_mismatch"), download_hoopr_asset(
            client, replace(asset, size=asset.size + 1),
        ):
            pytest.fail("truncated content reached the importer")
    assert len(seen) == 4
    with pytest.raises(HoopRAssetError, match="invalid_asset_schema"):
        list(asset_batches(BytesIO(b"unrelated,header\n1,2\n"), "csv", 1, identity_columns=("game_id",)))


def parquet_bytes(rows):
    from pyarrow import Table
    from pyarrow.parquet import write_table

    file = BytesIO()
    write_table(Table.from_pylist(rows), file, write_page_checksum=True)
    return file.getvalue()


def test_parquet_batches_preserve_large_identifiers_and_nulls():
    exact_id = 401234567890123456
    expected = [[{"id": exact_id, "value": None}], [{"id": exact_id + 1, "value": 3}]]
    file = BytesIO(parquet_bytes([row for batch in expected for row in batch]))
    assert list(asset_batches(file, "parquet", 1)) == expected
    assert list(asset_batches(file, "parquet", 1)) == expected
    with pytest.raises(HoopRAssetError, match="invalid_asset_data"):
        list(asset_batches(BytesIO(b"not parquet"), "parquet", 1))


@pytest.fixture
def bulk(migrated_database):
    engine, _ = migrated_database
    sessions = sessionmaker(engine)
    with sessions.begin() as session:
        run = HistoricalSyncRun(league="ncaab", request_id=uuid4())
        session.add(run)
        session.flush()
        run_id = run.id
    bodies = {}
    received = []

    def handle(request):
        received.append(request)
        data, etag = bodies[str(request.url)]
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304)
        return httpx.Response(200, content=data, headers={"ETag": etag})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        importer = HoopRImporter(sessions.begin, client, clock=lambda: NOW, batch_size=1)
        yield importer, sessions, run_id, bodies, received


def publish(bulk, dataset, data, *, season=2027, etag='"new"', digest=True, fmt="csv"):
    asset = asset_for(dataset, season, data, fmt, digest=digest)
    bulk[3][asset.url] = data, etag
    return asset


def test_bulk_replay_changes_only_affected_season_and_preserves_provenance(bulk):
    importer, sessions, run_id, _, received = bulk
    crosswalk = publish(bulk, "team_crosswalk", b"espn_team_id,espn_display_name,espn_conference,division\n"
                        b"10,North State,Fixture Conference,D-I\n")
    schedule = publish(bulk, "schedule", SCHEDULE)
    previous = publish(bulk, "schedule", SCHEDULE.replace(b"2027", b"2026").replace(b"2026-11", b"2025-11")
                       .replace(b"101,", b"91,").replace(b"102,", b"92,"), season=2026)
    assert importer.import_asset(crosswalk, run_id).status == "complete"
    assert importer.import_asset(previous, run_id).status == "partial"
    result = importer.import_asset(schedule, run_id)
    assert result.status == "partial"
    assert result.counts == {"rows": 2, "applied": 1}
    assert result.gaps == {"missing_final_scores": 1}

    team_box = publish(bulk, "team_box", b"game_id,team_id,rebounds,observed_at,available_at\n"
                       b"101,10,33,2026-11-09T03:00:00Z,2026-11-09T04:00:00Z\n")
    player_box = publish(bulk, "player_box", b"game_id,team_id,athlete_id,athlete_display_name,points\n"
                         b"101,10,100,Fixture Player,24\n")
    shot_row = {"game_id": 101, "id": 401234567890123456, "team_id": 10,
                "x": 4, "available_at": datetime(2026, 11, 9, 4, tzinfo=UTC)}
    shots = publish(bulk, "shots", parquet_bytes([shot_row]), fmt="parquet")
    for asset in (team_box, player_box, shots):
        assert importer.import_asset(asset, run_id).status == "complete"
    with sessions() as session:
        ids = dict(session.execute(select(ProviderGameLink.external_id, ProviderGameLink.game_id)).all())
        record_ids = dict(session.execute(select(HistoricalRecord.source_key, HistoricalRecord.id)).all())
        old = session.scalars(select(HistoricalSyncPartition).where(
            HistoricalSyncPartition.season == 2026)).one()
        old_snapshot = (old.asset_hash, old.checkpoint, old.updated_at)
        final = session.get(Game, ids["101"])
        sparse = session.get(Game, ids["102"])
        assert (final.status, final.home_score, final.away_score) == ("completed", 83, 70)
        assert final.date_precision == "exact" and final.game_date == date(2026, 11, 8)
        assert sparse.date_precision == "day" and sparse.start_time is sparse.home_score is None
        assert sparse.status == "scheduled"
        membership = session.get(TeamSeason, (final.home_team_id, 2027))
        assert membership.division == "D-I" and membership.conference_id is not None
        audit = session.scalars(select(GameResultChange).where(GameResultChange.game_id == final.id)).one()
        assert audit.historical_sync_run_id == run_id and audit.run_id is None and audit.fetched_at == NOW
        assert session.get(ProviderGameLink, audit.provider_game_link_id).external_id == "101"
        assert audit.source_timestamp == datetime(2026, 11, 9, 3, tzinfo=UTC)
        team = session.scalars(select(TeamGameStat)).one()
        player = session.scalars(select(PlayerGameStat)).one()
        shot = session.scalars(select(HistoricalRecord).where(HistoricalRecord.dataset == "shots")).one()
        assert team.stats["rebounds"] == "33" and player.stats["points"] == "24"
        assert player.available_at is player.observed_at is None
        assert team.available_at == shot.as_of == datetime(2026, 11, 9, 4, tzinfo=UTC)
        assert team.observed_at == audit.source_timestamp
        assert shot.payload["id"] == 401234567890123456 and shot.game_id == final.id
        assert session.scalar(select(func.count()).select_from(QuoteObservation)) == 0

    assert importer.import_asset(schedule, run_id).unchanged
    assert received[-1].headers["if-none-match"] == '"new"'
    changed = publish(bulk, "schedule", SCHEDULE.replace(b",83,70,", b",84,70,"), etag='"changed"')
    assert importer.import_asset(changed, run_id).gaps == {"contradictory_result": 1, "missing_final_scores": 1}
    assert "if-none-match" not in received[-1].headers
    changed_shots = publish(bulk, "shots", parquet_bytes([{**shot_row, "x": 5}]), fmt="parquet", etag='"changed"')
    importer.import_asset(changed_shots, run_id)
    with sessions() as session:
        assert dict(session.execute(select(ProviderGameLink.external_id, ProviderGameLink.game_id)).all()) == ids
        assert dict(session.execute(select(HistoricalRecord.source_key, HistoricalRecord.id)).all()) == record_ids
        old = session.scalars(select(HistoricalSyncPartition).where(
            HistoricalSyncPartition.season == 2026)).one()
        assert (old.asset_hash, old.checkpoint, old.updated_at) == old_snapshot
        assert session.get(Game, ids["101"]).home_score == 83
        assert session.scalar(select(func.count()).select_from(GameResultChange)) == 2
        assert session.scalar(select(HistoricalConflict.reason)) == "contradictory_result"
        assert session.scalar(select(HistoricalRecord.payload).where(HistoricalRecord.dataset == "shots"))["x"] == 5


def test_interruption_and_corruption_preserve_committed_prefix(bulk, monkeypatch):
    importer, sessions, run_id, bodies, _ = bulk
    asset = publish(bulk, "schedule", SCHEDULE)
    apply_row = importer_module.apply_hoopr_row

    def interrupt(session, selected, row, *args):
        result = apply_row(session, selected, row, *args)
        if row["game_id"] == "102":
            raise RuntimeError("fixture interruption")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(importer_module, "apply_hoopr_row", interrupt)
        with pytest.raises(RuntimeError, match="fixture interruption"):
            importer.import_asset(asset, run_id)
    with sessions() as session:
        partition = session.scalars(select(HistoricalSyncPartition)).one()
        assert partition.status == "running" and partition.checkpoint["row"] == 1
        assert partition.counts == {"rows": 1, "applied": 1}
        checkpoint = partition.checkpoint
        game_id = session.scalar(select(Game.id))
        assert session.scalar(select(func.count()).select_from(Game)) == 1

    bodies[asset.url] = SCHEDULE.replace(b",83,70,", b",99,70,"), '"bad"'
    assert importer.import_asset(asset, run_id).reason == "asset_hash_mismatch"
    with sessions() as session:
        partition = session.scalars(select(HistoricalSyncPartition)).one()
        assert partition.checkpoint == checkpoint and partition.asset_hash == asset.digest
        assert partition.counts == {"rows": 1, "applied": 1}
        assert session.get(Game, game_id).home_score == 83

    body = SCHEDULE + b'extra,"unterminated'
    corrupt = publish(bulk, "schedule", body)
    assert importer.import_asset(corrupt, run_id).reason == "invalid_asset_data"
    with sessions() as session:
        assert session.scalar(select(HistoricalSyncPartition.checkpoint)) == checkpoint

    publish(bulk, "schedule", SCHEDULE)
    with monkeypatch.context() as patch:
        def only_second(session, selected, row, *args):
            assert row["game_id"] == "102"
            return apply_row(session, selected, row, *args)

        patch.setattr(importer_module, "apply_hoopr_row", only_second)
        result = importer.import_asset(asset, run_id)
    assert result.counts == {"rows": 2, "applied": 1}
    with sessions() as session:
        partition = session.scalars(select(HistoricalSyncPartition)).one()
        assert partition.checkpoint == {"asset": asset.name, "size": asset.size, "row": 2, "finished": True}
        assert session.scalar(select(ProviderGameLink.game_id).where(ProviderGameLink.external_id == "101")) == game_id
        assert session.scalar(select(func.count()).select_from(GameResultChange)) == 1


def test_unmatched_dependent_asset_retries_after_its_schedule_arrives(bulk):
    importer, sessions, run_id, _, received = bulk
    box = publish(bulk, "team_box", b"game_id,team_id,rebounds\n101,10,33\n")
    assert importer.import_asset(box, run_id).gaps == {"unresolved_dependency": 1}
    with sessions() as session:
        raw = session.scalars(select(HistoricalRecord)).one()
        assert raw.team_id is raw.game_id is None
        raw_id = raw.id
        assert session.scalar(select(func.count()).select_from(TeamGameStat)) == 0
    importer.import_asset(publish(bulk, "schedule", SCHEDULE), run_id)
    assert importer.import_asset(box, run_id).status == "complete"
    assert "if-none-match" not in received[-1].headers
    with sessions() as session:
        stat = session.scalars(select(TeamGameStat)).one()
        assert stat.stats["rebounds"] == "33"
        raw = session.get(HistoricalRecord, raw_id)
        assert (raw.game_id, raw.team_id) == (stat.game_id, stat.team_id)
