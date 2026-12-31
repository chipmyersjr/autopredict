"""Manual Elo training through the API, worker and disposable PostgreSQL."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import elo_training
from app.elo import (Calibration, EloParameters, FrozenGame, GameCandidate, MarketLine, freeze_snapshot,
                     home_rating_difference, spread_probabilities)
from app.main import app
from app.models import EloTrainingJob, Game, HistoricalLine, StrategyVersion, Team, TeamSeason
from app.run_worker import serve
from app.seed_strategy import ELO_STRATEGY_ID, RANDOM_STRATEGY_ID, seed_elo_strategy, seed_strategy
from app.seed_user import seed_user
from app.strategy_versions import seed_baselines


STRATEGY = f"/api/strategies/{ELO_STRATEGY_ID}"
TRAIN = f"{STRATEGY}/training"
TIP = datetime(2019, 11, 1, 20, tzinfo=UTC)


@pytest.fixture
def training(migrated_database, monkeypatch):
    engine, _ = migrated_database
    monkeypatch.setattr("app.main.create_database_engine", lambda _: engine)
    assert seed_elo_strategy(engine)
    seed_user(engine)
    with TestClient(app) as client:
        yield client, engine


def start(client, request_id=None, **overrides):
    return client.post(TRAIN, json={"league": "ncaab", "start_season": 2020,
                                    "request_id": str(request_id or uuid4()), **overrides})


def job(client, job_id):
    response = client.get(f"{TRAIN}/{job_id}")
    assert response.status_code == 200, response.text
    return response.json()


def worker(engine):
    def unexpected_predictor(*args):
        raise AssertionError("Training called the prediction provider")

    asyncio.run(serve(engine, unexpected_predictor, once=True))


def add_finals(engine, margins, *, teams=None, offset=0):
    with Session(engine) as session, session.begin():
        if teams is None:
            home = Team(league="ncaab", name="West")
            away = Team(league="ncaab", name="East")
            session.add_all([home, away])
            session.flush()
            teams = (home.id, away.id)
            for team in teams:
                session.add(TeamSeason(team_id=team, league="ncaab", season=2020, division="Division I"))
        for day, margin in enumerate(margins, start=offset):
            session.add(Game(
                league="ncaab", season=2020, status="completed",
                home_team="West", away_team="East", home_team_id=teams[0], away_team_id=teams[1],
                start_time=TIP + timedelta(days=day), neutral_site=day % 2 == 0,
                home_score=70 + margin, away_score=70,
            ))
        return teams


def forecast(config, teams):
    home, away = (config["ratings"][str(team)] for team in teams)
    difference = home_rating_difference(home, away, False, EloParameters(**config["parameters"]))
    calibration = Calibration(**config["calibration"])
    return spread_probabilities(calibration.mean_margin(difference), calibration.residual_sd, -3.5)


def test_snapshot_storage_round_trip():
    fixture = GameCandidate("id", 2020, TIP.date(), TIP, "west", "east", 72, 70, True, True, True)
    line = MarketLine("line", "fixture", "book", "closing", -3.5, 1.9, 1.9, TIP - timedelta(hours=1))
    snapshot = freeze_snapshot([fixture], TIP + timedelta(days=1), {"id": [line]})
    restored = elo_training.SNAPSHOT.validate_python(elo_training.SNAPSHOT.dump_python(snapshot, mode="json"))
    assert restored == snapshot
    assert isinstance(restored.games[0], FrozenGame)


def test_seed_and_insufficient_data(training):
    client, engine = training
    assert not seed_elo_strategy(engine)
    with engine.begin() as connection:
        seed_baselines(connection)
    assert client.get(f"{STRATEGY}/versions").json() == []
    detail = client.get(STRATEGY).json()
    assert detail["type"] == "elo"
    assert detail["latest_training_job_id"] is detail["latest_artifact"] is None
    assert start(client, league="ncaaf").status_code == 422
    assert start(client, carry=1.1).status_code == 422
    assert start(client, k=0).status_code == 422

    seed_strategy(engine)
    assert client.post(f"/api/strategies/{RANDOM_STRATEGY_ID}/training",
                       json={"league": "ncaab", "request_id": str(uuid4()), "start_season": 2020}).status_code == 422
    request_id = uuid4()
    result = start(client, request_id)
    assert result.status_code == 202, result.text
    job_id = result.json()["job_id"]
    assert result.json()["status"] == "queued"
    assert client.get(f"/api/strategies/{RANDOM_STRATEGY_ID}/training/{job_id}").status_code == 404
    worker(engine)
    failed = job(client, job_id)
    assert failed["status"] == "failed" and failed["error"] == "insufficient_data"
    assert "Import more" in failed["message"]
    assert start(client, request_id).json() == failed
    assert client.get(f"{STRATEGY}/versions").json() == []


def test_concurrent_requests_reuse_one_job_and_version(training):
    client, engine = training
    add_finals(engine, [2, 12, -6, 18, -8, 5, 24, -3, 8, 15])
    barrier = Barrier(2)
    request_ids = [uuid4(), uuid4()]

    def submit(request_id):
        barrier.wait()
        return start(client, request_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(submit, request_ids)
    assert first.status_code == second.status_code == 202
    assert first.json()["job_id"] == second.json()["job_id"]
    assert start(client, k=25).status_code == 409
    worker(engine)
    worker(engine)
    for key in request_ids:
        assert start(client, key).json()["status"] == "completed"
        assert start(client, key, k=25).status_code == 409
    version, = client.get(f"{STRATEGY}/versions").json()
    assert version["version_number"] == 1 and version["stale"] is False
    assert client.post(f"{STRATEGY}/versions", json={
        "description": "Manual edit", "expected_latest_id": version["id"], "config": version["config"],
    }).status_code == 422
    with pytest.raises(IntegrityError, match="Strategy versions are immutable"):
        with Session(engine) as session, session.begin():
            session.execute(update(StrategyVersion).where(StrategyVersion.id == UUID(version["id"]))
                            .values(config={}))
    assert not seed_elo_strategy(engine)
    assert client.get(f"{STRATEGY}/versions").json() == [version]
    # Later market evidence does not change the eligible rating results.
    with Session(engine) as session, session.begin():
        game = session.scalar(select(Game).where(Game.start_time == TIP))
        session.add(HistoricalLine(game_id=game.id, provider="fixture", book="book", line_kind="closing",
                                   home_spread=-3.5, known_at=TIP - timedelta(hours=1),
                                   content_hash="fixture", payload={}))
    assert client.get(f"{STRATEGY}/versions").json() == [version]


def test_frozen_inputs_survive_reclaim_and_older_artifact_reproduces(training):
    client, engine = training
    teams = add_finals(engine, [2, 12, -6, 18, -8, 5, 24, -3, 8, 15])
    queued = start(client).json()
    claim = elo_training.claim_next(engine)
    assert str(claim.job_id) == queued["job_id"]
    assert elo_training._freeze_inputs(engine, claim)
    running = job(client, queued["job_id"])
    assert running["status"] == "running" and running["started_at"]
    assert client.get(STRATEGY).json()["latest_training_status"] == "running"
    add_finals(engine, [-27], teams=teams, offset=10)
    with Session(engine) as session, session.begin():
        row = session.get(EloTrainingJob, claim.job_id)
        row.lease_expires_at = datetime(2010, 1, 1, tzinfo=UTC)
    replacement = elo_training.claim_next(engine)
    assert replacement.job_id == claim.job_id and replacement.token != claim.token
    elo_training.process_claim(engine, claim)
    assert job(client, queued["job_id"])["status"] == "running"
    elo_training.process_claim(engine, replacement)
    version, = client.get(f"{STRATEGY}/configurations").json()
    config = version["config"]
    assert config["coverage"]["games"] == 10
    assert datetime.fromisoformat(config["cutoff"]) == datetime.fromisoformat(running["started_at"])
    assert config["league"] == "ncaab" and config["code_version"]
    assert config["splits"]["test"]["games"] > 0
    assert version["stale"] is True
    expected = forecast(config, teams)

    newer = start(client).json()
    worker(engine)
    detail = client.get(STRATEGY).json()
    assert detail["latest_training_job_id"] == newer["job_id"]
    assert detail["latest_training_status"] == "completed"
    assert detail["latest_artifact"]["coverage"]["games"] == 11
    assert detail["latest_artifact"]["stale"] is False
    second, first = client.get(f"{STRATEGY}/configurations").json()
    assert second["parent_version_id"] == first["id"] == version["id"]
    assert second["version_number"] == 2 and first == version
    assert forecast(first["config"], teams) == expected
    assert second["config"]["fingerprint"] != first["config"]["fingerprint"]


def test_publication_failure_rolls_back_new_version(training, monkeypatch, caplog):
    client, engine = training
    add_finals(engine, [2, 12, -6, 18, -8, 5, 24, -3, 8, 15])
    assert start(client).status_code == 202
    worker(engine)
    original = client.get(STRATEGY).json()["latest_artifact"]
    assert original["version_number"] == 1
    publish = elo_training._publish

    def fail_after_insert(*args):
        publish(*args)
        raise RuntimeError("private fixture failure")

    monkeypatch.setattr(elo_training, "_publish", fail_after_insert)
    retry = start(client, k=25).json()
    worker(engine)
    result = job(client, retry["job_id"])
    assert result["status"] == "failed" and result["error"] == "publication_failed"
    assert result["version_id"] is None and "private fixture" not in result["message"]
    assert "publication_failed, RuntimeError" in caplog.text
    assert "private fixture" not in caplog.text
    assert client.get(STRATEGY).json()["latest_artifact"] == original
    with Session(engine) as session:
        stored, = session.scalars(select(StrategyVersion)).all()
        assert stored.id == UUID(original["id"])
