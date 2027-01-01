"""Manual historical sync through the real routes and fenced worker."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Barrier
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import historical_jobs, historical_sync
from app.historical_jobs import HistoricalOwner
from app.hoopr_assets import DATASETS
from app.main import app
from app.models import (Game, GameResultChange, HistoricalLine, HistoricalRecord, HistoricalSyncPartition,
                        HistoricalSyncWork, ProviderCallReservation, WeeklyRefreshBucket)
from app.refresh_admission import OwnershipLost
from app.run_worker import serve
from app.settings import Settings
from test_hoopr_import import SCHEDULE, asset_for
from test_monitor import output, records


NOW = datetime(2026, 12, 30, tzinfo=UTC)
START = datetime(2026, 11, 4, tzinfo=UTC)
END = START + timedelta(days=7)
GAMES = "/api/historical/sync"
COVERAGE = "/api/historical/coverage"
FINAL = {"id": 201, "season": 2027, "startDate": "2026-11-08T21:00:00Z", "status": "final",
         "homeTeamId": 31, "awayTeamId": 32, "homeTeam": "Western", "awayTeam": "Eastern",
         "homePoints": 72, "awayPoints": 65, "venue": "Fixture Pavilion"}
BULK = SCHEDULE.splitlines(keepends=True)
CURRENT = b"".join(BULK[:2])
OLD = CURRENT.replace(b"101,2027", b"100,2017").replace(b"2026", b"2016")


def test_plan_works_recent_seasons_in_dependency_order():
    assets = [asset_for(dataset, season, CURRENT) for dataset, season in (
        ("shots", 2027), ("schedule", 2026), ("schedule", 2027), ("team_crosswalk", 2027))]
    plan = historical_sync.plan_work(assets, NOW)
    assert plan[0]["dataset"] == "team_crosswalk"
    assert plan[1]["dataset"] == "schedule"
    assert plan[2]["dataset"] == "games"
    assert next(item for item in plan if item["season"] == 2026)["dataset"] == "schedule"
    assert {item["dataset"] for item in plan if item["season"] == 1949} == {"games"}
    assert all(datetime.fromisoformat(item["spec"]["end"]) - datetime.fromisoformat(
        item["spec"]["start"]) <= timedelta(days=7) for item in plan if item["source"] == "cbbd")


@pytest.fixture
def history(migrated_database, monkeypatch):
    engine, _ = migrated_database
    monkeypatch.setattr("app.main.create_database_engine", lambda _: engine)
    monkeypatch.setattr("app.historical_api.Settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr(historical_sync, "db_now", lambda _: NOW)
    planner = historical_sync.plan_work

    def fixture_plan(assets, now):
        return [item for item in planner(assets, now) if item["source"] == "hoopr" or (
            item["season"] == 2027 and item["slice_key"] == START.date().isoformat())]

    monkeypatch.setattr(historical_sync, "plan_work", fixture_plan)
    with TestClient(app) as client:
        yield client, engine


def post(client, request_id=None, league="ncaab"):
    response = client.post(GAMES, json={"request_id": str(request_id or uuid4()), "league": league})
    assert response.status_code == 202, response.text
    return response.json()["job_id"]


def view(client, job):
    response = client.get(f"{GAMES}/{job}")
    assert response.status_code == 200, response.text
    return response.json()


class Feeds:
    def __init__(self):
        self.bulk_calls = []
        self.college_calls = []
        self.include_unsupported = True
        self.status = 200
        self.final = dict(FINAL)

    def bulk(self, request):
        path = request.url.path
        if "/tags/" in path:
            return httpx.Response(200, json={"id": 1}) if path.endswith(DATASETS["schedule"][0]) else httpx.Response(404)
        assets = {"mbb_schedule_2027.csv": CURRENT, "mbb_schedule_2017.csv": OLD}
        if self.include_unsupported:
            assets["mbb_schedule_2018.rds"] = b"fixture"
        if path.endswith("/assets"):
            return httpx.Response(200, json=[
                {"name": key, "size": len(body), "digest": f"sha256:{sha256(body).hexdigest()}"}
                for key, body in assets.items()])
        filename = path.rsplit("/", 1)[-1]
        self.bulk_calls.append((filename, request.headers.get("If-None-Match")))
        if request.headers.get("If-None-Match"):
            return httpx.Response(304)
        return httpx.Response(200, content=assets[filename], headers={"ETag": '"fixture"'})

    def college(self, request):
        assert request.url.host == "api.collegebasketballdata.com"
        path = request.url.path
        self.college_calls.append(path)
        if self.status != 200:
            return httpx.Response(self.status, text="private fixture token", headers={"Retry-After": "30"})
        rows = {
            "/games": [self.final],
            "/lines": [{"gameId": 201, "lines": [{"provider": "Fixture", "spread": -3.5, "spreadOpen": -2.5}]}],
            "/games/teams": [{"gameId": 201, "teams": [
                {"teamId": 31, "stats": {"rebounds": 10}}, {"teamId": 32, "stats": {"rebounds": 12}},
            ]}],
            "/games/players": [{"gameId": 201, "teams": [
                {"teamId": 31, "players": [{"playerId": 80, "name": "Fixture Athlete", "stats": {"points": 12}}]},
            ]}],
        }
        return httpx.Response(200, json=rows[path])


def drain(engine, monkeypatch, feeds, *, key="", college=None, reserve=150):
    real_process = historical_sync.process_claim

    async def with_fixtures(engine, claim, settings):
        await real_process(engine, claim, settings, bulk_transport=httpx.MockTransport(feeds.bulk),
                           college_transport=httpx.MockTransport(college or feeds.college))

    with monkeypatch.context() as patch:
        patch.setattr(historical_sync, "process_claim", with_fixtures)
        asyncio.run(serve(engine, None, once=True, historical_settings=Settings(
            _env_file=None, cbbd_api_key=key, college_refresh_reserve_calls=reserve)))


def test_start_race_and_terminal_idempotency(history):
    client, _ = history
    first, second = uuid4(), uuid4()
    barrier = Barrier(2)

    def race(request_id):
        barrier.wait(timeout=5)
        return post(client, request_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        a, b = executor.map(race, (first, second))
    assert a == b
    assert client.get(COVERAGE).json()["active_job_id"] == a
    assert client.post(f"{GAMES}/{a}/cancel").json()["status"] == "canceled"
    assert client.post(f"{GAMES}/{a}/cancel").json()["status"] == "canceled"
    assert post(client, first) == post(client, second) == a
    assert post(client) != a
    assert client.get(COVERAGE, params={"league": "ncaaf"}).status_code == 422
    assert client.post(GAMES, json={"league": "ncaaf", "request_id": str(uuid4())}).status_code == 422
    assert client.get(f"{GAMES}/{uuid4()}").status_code == 404


def test_keyless_bulk_paginated_errors_and_retry_with_corrected_credentials(history, monkeypatch, output):
    client, engine = history
    feeds = Feeds()
    first = post(client)
    assert not records(output)
    drain(engine, monkeypatch, feeds, key=" ")
    assert view(client, first)["status"] == "partial"
    assert feeds.college_calls == []
    first_coverage = client.get(COVERAGE).json()
    assert first_coverage["active_job_id"] is None
    assert first_coverage["totals"]["games"] == 2
    assert first_coverage["totals"]["expected_games"] is None
    assert first_coverage["source_quota"]["used"] == 0
    errors = f"{GAMES}/{first}/errors"
    page = client.get(errors, params={"limit": 1}).json()
    assert (page["total"], page["next_offset"]) == (2, 1)
    assert page["items"][0]["required_env"] == "CBBD_API_KEY"
    page2 = client.get(errors, params={"limit": 1, "offset": 1}).json()
    assert page2["items"][0]["reason"] == "unsupported_asset_format"
    assert page2["next_offset"] is None
    assert client.get(errors, params={"limit": 101}).status_code == 422

    feeds.status, feeds.include_unsupported = 403, False
    rejected = post(client)
    drain(engine, monkeypatch, feeds, key="fake-rejected")
    failed = view(client, rejected)
    assert failed["status"] == "partial"
    assert failed["error"]["reason"] == "rejected_credentials"
    assert "private fixture token" not in str(failed)
    assert feeds.college_calls == ["/games"]

    feeds.status = 200
    restored = post(client)
    drain(engine, monkeypatch, feeds, key="fixture-only")
    done = view(client, restored)
    assert done["status"] == "complete", done
    assert done["counts"] == {"rows": 6, "applied": 6, "unchanged": 2}
    assert [(filename, validator) for filename, validator in feeds.bulk_calls if filename.endswith("2017.csv")] == [
        ("mbb_schedule_2017.csv", None)]
    assert feeds.bulk_calls.count(("mbb_schedule_2027.csv", '"fixture"')) == 2
    coverage = client.get(COVERAGE).json()
    assert coverage["latest_job_id"] == restored
    assert coverage["last_success_at"] == done["finished_at"]
    assert coverage["totals"]["final_scores"] == 3
    recent = coverage["seasons"][0]
    assert (recent["linked_teams"], recent["team_box_scores"], recent["player_box_scores"], recent["lines"]) == (4, 1, 1, 1)
    assert coverage["source_quota"]["used"] == 5
    assert view(client, first)["counts"]["rows"] == 2
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(WeeklyRefreshBucket)) == 0
        assert session.scalar(select(func.count()).select_from(GameResultChange).where(
            GameResultChange.historical_sync_run_id == UUID(restored))) == 1
        lines = list(session.scalars(select(HistoricalLine)))
        assert len(lines) == 2
        assert all(line.home_price is None and line.away_price is None and line.known_at is None for line in lines)

    feeds.final["homePoints"] = 99
    conflicting = post(client)
    drain(engine, monkeypatch, feeds, key="fixture-only")
    assert view(client, conflicting)["status"] == "partial"
    conflicts = client.get(f"{GAMES}/{conflicting}/errors").json()
    assert conflicts["total"] == 2
    assert conflicts["items"][1]["reason"] == "contradictory_result"
    assert conflicts["items"][1]["conflict_id"]
    with Session(engine) as session:
        assert session.scalar(select(Game.home_score).where(Game.home_team == "Western")) == 72

    rows = records(output)
    expected = [(first, "partial"), (rejected, "partial"), (restored, "complete"), (conflicting, "partial")]
    assert len(rows) == 2 * len(expected)
    for (start, result), (job_id, status) in zip(zip(rows[::2], rows[1::2]), expected):
        assert (start["event"], result["event"]) == ("historical_sync_started", "historical_sync_result")
        assert start["attributes"]["job_id"] == job_id
        assert start["attributes"]["league"] == "ncaab" and start["attributes"]["status"] == "running"
        duration = result["attributes"]["duration_ms"]
        assert isinstance(duration, (int, float)) and duration >= 0
        assert result["attributes"] == dict(start["attributes"], status=status, duration_ms=duration)
    assert "private fixture token" not in output.getvalue()


def test_cancel_in_flight_fences_call_and_allows_retry(history, monkeypatch, output):
    client, engine = history
    feeds = Feeds()
    feeds.include_unsupported = False
    job = post(client)

    def cancel_while_fetching(request):
        assert client.post(f"{GAMES}/{job}/cancel").json()["status"] == "canceled"
        return feeds.college(request)

    drain(engine, monkeypatch, feeds, key="fake", college=cancel_while_fetching)
    assert view(client, job)["status"] == "canceled"
    start, = records(output)
    assert start["event"] == "historical_sync_started" and start["attributes"]["job_id"] == job
    assert client.get(COVERAGE).json()["totals"]["games"] == 1
    with Session(engine) as session:
        call = session.scalar(select(ProviderCallReservation))
        assert call.status == "unknown"
        assert session.scalar(select(Game).where(Game.home_team == "Western")) is None
    retry = post(client)
    drain(engine, monkeypatch, feeds, key="fake")
    assert view(client, retry)["status"] == "complete"
    assert client.get(COVERAGE).json()["totals"]["games"] == 3


def test_sync_worker_failure_emits_durable_result(history, monkeypatch, output):
    client, engine = history
    job = post(client)

    def fail(*_):
        raise RuntimeError("private discovery exception")

    monkeypatch.setattr(historical_sync, "_discover", fail)
    drain(engine, monkeypatch, Feeds())
    assert view(client, job)["status"] == "failed"
    start, result = records(output)
    assert (start["event"], result["event"]) == ("historical_sync_started", "historical_sync_result")
    assert start["attributes"]["operation_id"] == result["attributes"]["operation_id"]
    assert result["attributes"]["job_id"] == job and result["attributes"]["status"] == "failed"
    assert "private discovery exception" not in output.getvalue()


def test_budget_pause_keeps_processing_public_bulk(history, monkeypatch):
    client, engine = history
    feeds = Feeds()
    feeds.include_unsupported = False
    job = post(client)
    drain(engine, monkeypatch, feeds, key="fake", reserve=900)
    status = view(client, job)
    assert status["status"] == "quota_paused"
    assert status["error"]["reason"] == "provider_budget"
    assert status["partition_counts"]["pending"] == 3
    assert feeds.college_calls == []
    coverage = client.get(COVERAGE).json()
    assert coverage["totals"]["games"] == 2
    recent = coverage["seasons"][0]
    assert recent["expected_games"] is None
    assert recent["pending_partitions"] == recent["sources"]["cbbd"]["pending_partitions"] == 3
    assert recent["sources"]["cbbd"]["gaps"] == {"provider_budget": 1}


def test_rate_limit_pauses_only_cbbd(history, monkeypatch):
    client, engine = history
    feeds = Feeds()
    feeds.status = 429
    job = post(client)
    drain(engine, monkeypatch, feeds, key="fixture-only")

    status = view(client, job)
    assert status["status"] == "quota_paused"
    assert status["error"]["reason"] == "provider_rate_limit"
    assert status["error"]["retry_at"]
    assert feeds.college_calls == ["/games"]
    coverage = client.get(COVERAGE).json()
    assert coverage["totals"]["games"] == 2
    assert coverage["source_quota"]["used"] == 1
    assert datetime.fromisoformat(coverage["source_quota"]["retry_at"]) == datetime.fromisoformat(
        status["error"]["retry_at"])


def test_batch_rollback_and_reclaimed_checkpoint(history, monkeypatch):
    client, engine = history
    job = UUID(post(client))
    owner = HistoricalOwner(engine, historical_jobs.claim_next(engine))
    with owner.transaction() as session:
        work = HistoricalSyncWork(run_id=job, position=1, source="cbbd", dataset="team_stats", season=2027,
                                  slice_key=START.date().isoformat(), spec={}, status="running")
        session.add(work)
        part = historical_sync._partition(session, work)
        part.checkpoint, part.status, part.last_run_id, part.last_attempt_at = {}, "running", job, NOW
        session.flush()
        session.expunge(work)
    rows = [{"index": index} for index in range(101)]

    class Interrupted(Exception):
        pass

    def apply(session, dataset, season, row, run_id, fetched):
        index = row["index"]
        session.add(HistoricalRecord(league="ncaab", dataset=dataset, provider="cbbd", season=season,
                                     source_key=str(index), content_hash="0" * 64, payload=row))
        if index == stop_at:
            raise Interrupted()

    monkeypatch.setattr(historical_sync, "apply_row", apply)
    stop_at = 10
    with pytest.raises(Interrupted):
        historical_sync._batch(owner, work, START, END, rows)
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(HistoricalRecord)) == 0
    stop_at = 100
    with pytest.raises(Interrupted):
        historical_sync._batch(owner, work, START, END, rows)
    assert view(client, job)["counts"]["rows"] == 100
    assert view(client, job)["current_partition"]["checkpoint"]["offset"] == 100
    owner.release()
    replacement = HistoricalOwner(engine, historical_jobs.claim_next(engine))
    assert replacement.claim.generation == owner.claim.generation + 1
    with pytest.raises(OwnershipLost), owner.transaction():
        pytest.fail("Expired owner entered a write transaction")
    stop_at = None
    historical_sync._batch(replacement, work, START, END, rows)
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(HistoricalRecord)) == 101
        assert session.scalar(select(HistoricalSyncPartition)).checkpoint == {"through": END.isoformat()}
    assert view(client, job)["counts"]["rows"] == 101
