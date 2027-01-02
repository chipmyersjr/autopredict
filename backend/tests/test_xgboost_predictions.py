import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import StringIO
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import monitor
from app.model_artifacts import write_xgboost_artifact
from app.models import Game, StrategyVersion
from app.predictors import PredictionFailure, PredictionInput, get_predictor
from app.run_worker import serve
from app.schemas import BetDecision
from app.seed_strategy import XGBOOST_STRATEGY_ID
from app.xgboost_features import FEATURE_VERSION
from app.xgboost_predictor import spread_prediction
from test_elo_training import add_finals, add_spread_games
from test_xgboost_training import training


def quoted_input(line, sides=("home", "away")):
    game, market = uuid4(), uuid4()
    return PredictionInput(game, "West", "East", datetime.now(UTC), tuple(
        BetDecision(game_id=game, market_id=market, selection_id=uuid4(), side=side,
                    line=spread, price=Decimal("1.90"))
        for side, spread in zip(sides, (Decimal(line), -Decimal(line)))
    ))


@pytest.mark.parametrize(("margin", "line", "residuals", "pick"), [
    (8, "-5.5", [-3, -2.5, -2, 1], 0),
    (-8, "5.5", [1, 2, 2.5, 3], 1),
    (-3, "5.5", [-3, -2.5, -2, 1], 0),
    (3, "-5.5", [1, 2, 2.5, 3], 1),
])
@pytest.mark.parametrize("sides", [("home", "away"), ("West", "East")])
def test_signed_spread_and_confidence_exclude_pushes(margin, line, residuals, pick, sides):
    value = quoted_input(line, sides)
    prediction = spread_prediction(value, margin, residuals)
    assert prediction.selection_id == value.selections[pick].selection_id
    assert prediction.confidence == 67


def test_signed_edge_sets_side_even_when_residuals_favor_the_other_side():
    value = quoted_input("-5.5")
    prediction = spread_prediction(value, 8, [-10, -9, -8])
    assert prediction.selection_id == value.selections[0].selection_id
    assert prediction.confidence == 0


@pytest.mark.parametrize(("margin", "residuals", "reason"), [
    (5.5, [1, 2, 3], "xgboost_exact_tie"),
    (8, [], "xgboost_insufficient_calibration"),
    (8, [-2.5, -2.5, -2.5], "xgboost_insufficient_calibration"),
    (8, [-3, -2.5, -2, -2.5], "xgboost_insufficient_calibration"),
])
def test_skip_ties_or_insufficient_decisive_residuals(margin, residuals, reason):
    with pytest.raises(PredictionFailure, match=reason):
        spread_prediction(quoted_input("-5.5"), margin, residuals)


def test_pinned_artifact_worker_replay_and_settlement(training, monkeypatch):
    from xgboost import XGBRegressor

    client, engine, artifacts = training
    teams = add_finals(engine, [2, 12, -6, 18, -8, 5, 24, -3, 8, 15])
    rated, quote, unrated, unquoted, football = add_spread_games(engine, teams)
    with Session(engine) as session, session.begin():
        untimed = Game(league="ncaab", season=2020, status="scheduled", home_team="West",
                       away_team="East", date_precision="day", game_date=datetime.now(UTC).date())
        session.add(untimed)
        session.flush()
        untimed_id = str(untimed.id)

    def submit(games, version=None):
        payload = dict(strategy_id=str(XGBOOST_STRATEGY_ID), game_ids=games,
                       starting_bankroll="100", stake_per_bet="10")
        if version:
            payload["strategy_version_id"] = str(version)
        return client.post("/api/runs", headers={"Idempotency-Key": str(uuid4())}, json=payload)

    assert "not trained" in submit([rated]).json()["detail"]
    pins = []
    with Session(engine) as session, session.begin():
        for number, (margin, artifact_status, residuals) in enumerate([
            (8, "valid", [-6, -4.5, 0, 1]),
            (-8, "valid", [-6, -4.5, 0, 1]),
            (8, "missing", [-6, -4.5, 0, 1]),
            (8, "bad_checksum", [-6, -4.5, 0, 1]),
            (3.5, "valid", [-6, -4.5, 0, 1]),
            (8, "valid", []),
        ], 1):
            version_id = uuid4()
            checksum = "0" * 64
            if artifact_status != "missing":
                model = XGBRegressor(n_estimators=1, max_depth=1, n_jobs=1,
                                     device="cpu", tree_method="hist", base_score=margin)
                model.fit([[0, 0], [1, 1]], [margin, margin])
                stored_checksum = write_xgboost_artifact(artifacts, version_id, model)
                if artifact_status == "valid":
                    checksum = stored_checksum
            session.add(StrategyVersion(
                id=version_id, strategy_id=XGBOOST_STRATEGY_ID, version_number=number,
                description="Fictional CPU margin fixture",
                config=dict(league="ncaab", artifact_format="ubj", artifact_checksum=checksum,
                            code_version=FEATURE_VERSION,
                            feature_schema=dict(version=FEATURE_VERSION,
                                                columns=["elo_difference", "home_effective_fg_pct"]),
                            calibration=dict(residuals=residuals)),
            ))
            pins.append(version_id)
    assert submit([football], pins[0]).status_code == 422
    assert submit([rated], uuid4()).status_code == 422
    assert submit([unquoted], pins[0]).status_code == 409

    # Drop any in-memory state before opening a new worker engine.
    response = submit([rated, unrated, unquoted, untimed_id], pins[0])
    assert response.status_code == 201, response.text
    run_id = response.json()["run"]["id"]
    restart_engine = create_engine(engine.url)
    output = StringIO()
    monkeypatch.setattr(monitor.logger.handlers[0], "stream", output)
    try:
        def run_worker():
            asyncio.run(serve(restart_engine, lambda kind, config, _: get_predictor(
                kind, config, engine=restart_engine, artifact_dir=artifacts), once=True))

        run_worker()
        execution = client.get(f"/api/runs/{run_id}/execution").json()
        assert execution["status"] == "completed"
        assert [game["skip_reason"] for game in execution["games"]] == [
            None, "xgboost_missing_inputs", "spread_unavailable", "xgboost_missing_inputs",
        ]
        for pin, reason in zip(pins[2:-1] + [None], [
            "xgboost_missing_artifact", "xgboost_invalid_artifact",
            "xgboost_exact_tie", "xgboost_insufficient_calibration",
        ]):
            response = submit([rated], pin)
            assert response.status_code == 201, response.text
            assert response.json()["run"]["strategy_version_id"] == str(pin or pins[-1])
            new_run = response.json()["run"]["id"]
            run_worker()
            game, = client.get(f"/api/runs/{new_run}/execution").json()["games"]
            assert (game["state"], game["attempts"], game["skip_reason"]) == ("skipped", 1, reason)
    finally:
        restart_engine.dispose()

    events = [json.loads(line.removeprefix("MONITOR ")) for line in output.getvalue().splitlines()]
    assert [(event["event"], event["attributes"]["reason"], event["attributes"]["strategy_version"])
            for event in events] == [
        ("prediction_failed", "xgboost_missing_inputs", str(pins[0])),
        ("prediction_failed", "xgboost_missing_artifact", str(pins[2])),
        ("prediction_failed", "xgboost_invalid_artifact", str(pins[3])),
        ("prediction_failed", "xgboost_exact_tie", str(pins[4])),
        ("prediction_failed", "xgboost_insufficient_calibration", str(pins[5])),
    ]
    assert client.get(f"/api/runs/{run_id}").json()["strategy_version_id"] == str(pins[0])
    bet, = client.get(f"/api/runs/{run_id}/bets").json()
    assert bet["side"] == "home" and Decimal(bet["line"]) == Decimal("-3.5")
    assert bet["confidence"] == 67
    assert bet["quote_provenance"]["observation_id"] == quote
    with Session(engine) as session, session.begin():
        game = session.get(Game, UUID(rated))
        game.start_time = datetime.now(UTC) - timedelta(minutes=10)
        game.status, game.home_score, game.away_score = "completed", 80, 70
    settled = client.post(f"/api/runs/{run_id}/settle")
    assert settled.status_code == 200, settled.text
    assert settled.json()["bets"][0]["status"] == "won"
    evaluation = client.get(f"/api/runs/{run_id}/evaluation").json()
    assert evaluation["strategy_version_id"] == str(pins[0])
    assert [(row["game_id"], row["skip_reason"]) for row in evaluation["rows"]] == [
        (rated, None),
        (unrated, "xgboost_missing_inputs"),
        (unquoted, "spread_unavailable"),
        (untimed_id, "xgboost_missing_inputs"),
    ]
    prediction, = (row for row in evaluation["rows"] if row["prediction_id"] is not None)
    assert prediction["prediction_id"] == bet["prediction_id"]
    assert prediction["contract"] == "decisive-spread-v1"
    assert prediction["outcome"] == "won"
