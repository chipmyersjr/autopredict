"""Manual Elo training through the API, worker and disposable PostgreSQL."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import StringIO
import json
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import elo_training, monitor
from app.elo import (Calibration, EloParameters, FrozenGame, GameCandidate, MarketLine, freeze_snapshot,
                     home_rating_difference, spread_probabilities)
from app.main import app
from app.models import (EloTrainingJob, Game, HistoricalLine, Market, ProviderGameLink, QuoteObservation,
                        RefreshRun, Selection, StrategyVersion, Team, TeamSeason, WeeklyRefreshBucket)
from app.predictors import get_predictor
from app.run_worker import serve
from app.seed_strategy import ELO_STRATEGY_ID, RANDOM_STRATEGY_ID, seed_elo_strategy, seed_strategy
from app.seed_user import seed_user
from app.strategy_versions import seed_baselines
from test_monitor import output, records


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


def test_concurrent_requests_reuse_one_job_and_version(training, output):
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
    assert not records(output)
    worker(engine)
    worker(engine)
    for key in request_ids:
        assert start(client, key).json()["status"] == "completed"
        assert start(client, key, k=25).status_code == 409
    version, = client.get(f"{STRATEGY}/versions").json()
    assert version["version_number"] == 1 and version["stale"] is False
    began, result = records(output)
    assert (began["event"], result["event"]) == ("elo_training_started", "elo_training_result")
    assert began["attributes"]["job_id"] == first.json()["job_id"]
    assert began["attributes"]["league"] == "ncaab" and began["attributes"]["status"] == "running"
    duration = result["attributes"]["duration_ms"]
    assert isinstance(duration, (int, float)) and duration >= 0
    assert result["attributes"] == dict(began["attributes"], status="completed", duration_ms=duration)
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


def test_frozen_inputs_survive_reclaim_and_older_artifact_reproduces(training, output):
    client, engine = training
    teams = add_finals(engine, [2, 12, -6, 18, -8, 5, 24, -3, 8, 15])
    queued = start(client).json()
    claim = elo_training.claim_next(engine)
    assert str(claim.job_id) == queued["job_id"]
    with Session(engine) as session, session.begin():
        elo_training._freeze_inputs(session, elo_training._owned_job(session, claim), elo_training.db_now(session))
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
    assert not records(output)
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


def test_publication_failure_rolls_back_new_version(training, monkeypatch, caplog, output):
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
    assert [(row["event"], row["attributes"]["status"]) for row in records(output)] == [
        ("elo_training_started", "running"), ("elo_training_result", "completed"),
        ("elo_training_started", "running"), ("elo_training_result", "failed"),
    ]
    assert records(output)[-1]["attributes"]["job_id"] == retry["job_id"]
    assert "private fixture" not in output.getvalue()
    assert result["version_id"] is None and "private fixture" not in result["message"]
    assert "publication_failed, RuntimeError" in caplog.text
    assert "private fixture" not in caplog.text
    assert client.get(STRATEGY).json()["latest_artifact"] == original
    with Session(engine) as session:
        stored, = session.scalars(select(StrategyVersion)).all()
        assert stored.id == UUID(original["id"])


def add_spread_games(engine, teams):
    now = datetime.now(UTC)
    with Session(engine) as session, session.begin():
        bucket = WeeklyRefreshBucket(week_start=now, week_end=now + timedelta(days=7))
        session.add(bucket)
        session.flush()
        refresh = RefreshRun(bucket_id=bucket.id, league="ncaab", status="succeeded",
                             started_at=now, deadline_at=now + timedelta(minutes=1), finished_at=now)
        session.add(refresh)
        session.flush()

        def add_game(*, league="ncaab", has_teams=True, has_quote=True):
            game = Game(league=league, season=2020, status="scheduled",
                        home_team="West", away_team="East", start_time=now + timedelta(days=1),
                        neutral_site=False)
            if has_teams:
                game.home_team_id, game.away_team_id = teams
            market = Market(type="spread", status="active", selections=[
                Selection(side="home", line=Decimal("-3.5"), price=Decimal("1.90"), is_active=True),
                Selection(side="away", line=Decimal("3.5"), price=Decimal("1.95"), is_active=True),
            ])
            game.markets.append(market)
            session.add(game)
            session.flush()
            if league == "ncaab":
                session.add(ProviderGameLink(game_id=game.id, league=league, provider="odds",
                                             external_id=str(game.id), season=game.season,
                                             home_identity=game.home_team, away_identity=game.away_team,
                                             fetched_at=now))
            quote = None
            if has_quote:
                quote = QuoteObservation(game_id=game.id, market_id=market.id, run_id=refresh.id,
                                         external_event_id=str(game.id), bookmaker="Fixture book",
                                         home_line=Decimal("-3.5"), away_line=Decimal("3.5"),
                                         home_price=Decimal("1.90"), away_price=Decimal("1.95"),
                                         source_timestamp=now, fetched_at=now, content_hash="a" * 64,
                                         is_current=True)
                session.add(quote)
                session.flush()
            return str(game.id), str(quote.id) if quote else None

        rated, quote = add_game()
        unrated, _ = add_game(has_teams=False)
        unquoted, _ = add_game(has_quote=False)
        football, _ = add_game(league="ncaaf", has_teams=False, has_quote=False)
        return rated, quote, unrated, unquoted, football


def test_elo_api_pins_old_version_through_execution_and_settlement(training, monkeypatch):
    client, engine = training
    teams = add_finals(engine, [2, 12, -6, 18, -8, 5, 24, -3, 8, 15])
    rated, quote, unrated, unquoted, football = add_spread_games(engine, teams)

    def submit(games, **fields):
        return client.post("/api/runs", headers={"Idempotency-Key": str(uuid4())},
                           json={"strategy_id": str(ELO_STRATEGY_ID), "game_ids": games,
                                 "starting_bankroll": "100", "stake_per_bet": "10", **fields})

    untrained = submit([rated])
    assert untrained.status_code == 422 and "not trained" in untrained.json()["detail"]
    assert start(client).status_code == 202
    worker(engine)
    first, = client.get(f"{STRATEGY}/configurations").json()

    assert start(client, home_advantage=10, k=40).status_code == 202
    worker(engine)
    second, _ = client.get(f"{STRATEGY}/configurations").json()
    seed_strategy(engine)
    random_version, = client.get(f"/api/strategies/{RANDOM_STRATEGY_ID}/configurations").json()
    assert submit([rated], strategy_version_id=random_version["id"]).status_code == 422
    assert submit([football], strategy_version_id=first["id"]).status_code == 422
    assert submit([rated, football], strategy_version_id=first["id"]).status_code == 422
    assert submit([unquoted], strategy_version_id=first["id"]).status_code == 409

    response = submit([rated, unrated, unquoted], strategy_version_id=first["id"])
    assert response.status_code == 201, response.text
    accepted = response.json()["run"]
    assert accepted["strategy_version_id"] == first["id"]
    run_id = accepted["id"]
    output = StringIO()
    monkeypatch.setattr(monitor.logger.handlers[0], "stream", output)
    asyncio.run(serve(engine, lambda kind, config, _: get_predictor(kind, config), once=True))
    events = [json.loads(line[len("MONITOR "):]) for line in output.getvalue().splitlines()]
    failure, = events
    assert failure["event"] == "prediction_failed"
    assert failure["attributes"]["reason"] == "elo_missing_rating"
    assert failure["attributes"]["next_state"] == "skipped"
    assert failure["attributes"]["strategy_version"] == first["id"]

    execution = client.get(f"/api/runs/{run_id}/execution").json()
    assert execution["status"] == "completed"
    assert [(row["state"], row["attempts"], row["skip_reason"]) for row in execution["games"]] == [
        ("bet_created", 1, None), ("skipped", 1, "elo_missing_rating"), ("skipped", 0, "spread_unavailable"),
    ]
    detail = client.get(f"/api/runs/{run_id}").json()
    assert detail["strategy_version_id"] == first["id"] != second["id"]
    assert detail["strategy_version"]["version_number"] == 1
    assert detail["strategy_version"]["config"] == first["config"]

    expected = forecast(first["config"], teams)
    side = "home" if expected.home_decisive >= 0.5 else "away"
    assert (expected.home_decisive >= 0.5) != (forecast(second["config"], teams).home_decisive >= 0.5)
    bet, = client.get(f"/api/runs/{run_id}/bets").json()
    assert bet["side"] == side
    assert bet["confidence"] == round(100 * max(expected.home_decisive, expected.away_decisive))
    assert bet["quote_provenance"]["observation_id"] == quote
    assert Decimal(bet["line"]) == (Decimal("-3.5") if side == "home" else Decimal("3.5"))
    assert Decimal(bet["price"]) == (Decimal("1.90") if side == "home" else Decimal("1.95"))

    incompatible = uuid4()
    with Session(engine) as session, session.begin():
        session.add(StrategyVersion(id=incompatible, strategy_id=ELO_STRATEGY_ID, version_number=3,
                                    description="Fixture for a model format newer than this worker",
                                    config={**second["config"], "code_version": "newer-fixture"}))
    assert submit([rated], strategy_version_id=str(incompatible)).status_code == 422
    assert submit([rated]).json()["run"]["strategy_version_id"] == second["id"]
    with Session(engine) as session, session.begin():
        game = session.get(Game, UUID(rated))
        game.start_time = datetime.now(UTC) - timedelta(minutes=10)
        game.status, game.home_score, game.away_score = "completed", 80, 70
    settled = client.post(f"/api/runs/{run_id}/settle")
    assert settled.status_code == 200, settled.text
    outcome = "won" if side == "home" else "lost"
    assert settled.json()["bets"][0]["status"] == outcome
    evaluation = client.get(f"/api/runs/{run_id}/evaluation").json()
    assert evaluation["strategy_version_id"] == first["id"]
    prediction = evaluation["rows"][0]
    assert prediction["prediction_id"] == bet["prediction_id"]
    assert prediction["quote_provenance"]["observation_id"] == quote
    assert prediction["quote_provenance"]["bookmaker"] == bet["quote_provenance"]["bookmaker"]
    assert prediction["outcome"] == outcome
    assert prediction["contract"] == "decisive-spread-v1"
    assert evaluation["all_forecasts"]["probability_contracts"]["decisive-spread-v1"]["scored_count"] == 1
