from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from io import StringIO
import json
import math
import os
from threading import Barrier
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from app import elo_training, monitor, xgboost_training
from app.main import app
from app.model_artifacts import load_xgboost_artifact
from app.models import StatisticalTrainingJob
from app.seed_strategy import XGBOOST_STRATEGY_ID, seed_xgboost_strategy
from app.seed_user import seed_user
from app.xgboost_features import FEATURE_COLUMNS, FeatureRow
from app.xgboost_fit import FitSettings, InsufficientTrainingData, chronological_splits, fit_model
from test_elo_training import TIP, add_finals, worker


STRATEGY = f"/api/strategies/{XGBOOST_STRATEGY_ID}"
TRAIN = f"{STRATEGY}/training"
SMALL = FitSettings(candidates=2, max_trees=8, threads=1, patience=2)


def samples(count):
    return tuple(FeatureRow(str(i), TIP + timedelta(days=i), (float(i),) + (math.nan,) * (len(FEATURE_COLUMNS) - 1),
                            i % 7 - 3) for i in range(count))


def test_dates_stay_together_and_late_labels_stay_out_of_fit():
    rows = samples(20)
    last_day = replace(rows[-1], game_id="doubleheader", tip=rows[-1].tip + timedelta(hours=1))
    rows = (replace(rows[0], result_available_at=rows[5].tip), *rows[1:], last_day)
    folds, pretest, test = chronological_splits(reversed(rows))
    assert [row.game_id for row in test] == ["17", "18", "19", "doubleheader"]
    assert len(folds) == 3
    assert rows[0] not in folds[0][0] and rows[0] in folds[1][0]
    previous = set()
    for fit, validation in folds:
        fit_ids = {row.game_id for row in fit}
        assert previous < fit_ids
        previous = fit_ids
        assert max(row.day for row in fit) < min(row.day for row in validation)
        assert max(row.day for row in validation) < min(row.day for row in test)
    assert len(pretest) == 17
    with pytest.raises(InsufficientTrainingData):
        chronological_splits(samples(4))


def test_holdout_does_not_change_model_selection_or_calibration():
    if os.environ.get("RUN_POSTGRES_TESTS") != "1":
        pytest.importorskip("xgboost")
    rows = samples(20)
    _, first = fit_model(rows, SMALL)
    _, second = fit_model(
        (*rows[:17], *(replace(row, margin=1000, values=(row.values[0], 1.0, *row.values[2:]))
                       for row in rows[17:])),
        SMALL,
    )
    assert first["feature_schema"]["columns"] == second["feature_schema"]["columns"] == ("elo_difference",)
    assert first["parameters"] == second["parameters"]
    assert first["calibration"] == second["calibration"]
    assert len(first["calibration"]["residuals"]) == first["splits"]["validation"]["games"]
    assert first["metrics"]["validation_mae"] == second["metrics"]["validation_mae"]
    assert second["metrics"]["test_mae"] > first["metrics"]["test_mae"]


def test_native_fit_deadline():
    with pytest.raises(TimeoutError):
        xgboost_training._bounded_fit(samples(20), SMALL, lambda: None, 0)


@pytest.fixture
def training(migrated_database, monkeypatch, tmp_path):
    engine, _ = migrated_database
    monkeypatch.setattr("app.main.create_database_engine", lambda _: engine)
    monkeypatch.setenv("MODEL_ARTIFACT_DIR", str(tmp_path))
    assert seed_xgboost_strategy(engine)
    seed_user(engine)
    process = xgboost_training.process_claim

    def small_fit(engine, claim, artifact_dir, **kwargs):
        return process(engine, claim, artifact_dir, settings=SMALL, **kwargs)

    monkeypatch.setattr(xgboost_training, "process_claim", small_fit)
    with TestClient(app) as client:
        yield client, engine, tmp_path


def submit(client, request_id=None, **settings):
    return client.post(TRAIN, json={"league": "ncaab", "request_id": str(request_id or uuid4()), **settings})


def test_insufficient_and_queued_cancel(training, monkeypatch):
    client, engine, _ = training
    output = StringIO()
    monkeypatch.setattr(monitor.logger.handlers[0], "stream", output)
    assert submit(client, start_season=2020).status_code == 422
    request_id = uuid4()
    path = f"{TRAIN}/{submit(client, request_id).json()['job_id']}"
    result = client.post(f"{path}/cancel").json()
    assert result["status"] == "cancelled"
    assert submit(client, request_id).json() == result
    assert elo_training.claim_next(engine, kind="xgboost") is None
    assert output.getvalue() == ""
    job_id = submit(client).json()["job_id"]
    path = f"{TRAIN}/{job_id}"
    worker(engine)
    failed = client.get(path).json()
    assert failed["status"] == "failed" and failed["error"] == "insufficient_data"
    assert "Import more" in failed["message"]
    assert client.get(f"{STRATEGY}/configurations").json() == []
    start, result = training_events(output)
    assert start["event"] == "xgboost_training_started"
    assert result["event"] == "xgboost_training_result"
    assert start["attributes"]["job_id"] == job_id
    assert result["attributes"] == dict(
        start["attributes"], status="failed", reason="insufficient_data",
        eligible_games=0, missing_feature_values=0, duration_ms=result["attributes"]["duration_ms"],
    )


def training_events(output):
    return [
        json.loads(line.removeprefix("MONITOR "))
        for line in output.getvalue().splitlines()
        if line.startswith("MONITOR ") and '"event":"xgboost_training_' in line
    ]


def test_reclaimed_job_reuses_frozen_inputs(training):
    client, engine, _ = training
    teams = add_finals(engine, [2, -3, 10, -9, 5])
    assert submit(client).status_code == 202
    claim = elo_training.claim_next(engine, kind="xgboost")
    cutoff, rows = xgboost_training._freeze(engine, claim)
    add_finals(engine, [14], teams=teams, offset=5)
    with Session(engine) as session, session.begin():
        session.get(StatisticalTrainingJob, claim.job_id).lease_expires_at = TIP
    replacement = elo_training.claim_next(engine, kind="xgboost")
    assert replacement.job_id == claim.job_id and replacement.token != claim.token
    new_cutoff, new_rows = xgboost_training._freeze(engine, replacement)
    assert cutoff == new_cutoff
    assert [(row.game_id, row.result_available_at) for row in new_rows] == [
        (row.game_id, row.result_available_at) for row in rows
    ]
    assert len(new_rows) == 5
    assert math.isnan(new_rows[-1].values[FEATURE_COLUMNS.index("home_turnovers")])


def test_publication_coalescing_cancel_timeout_and_write_failure(training, monkeypatch):
    client, engine, directory = training
    output = StringIO()
    monkeypatch.setattr(monitor.logger.handlers[0], "stream", output)
    add_finals(engine, [2, 12, -6, 18, -8, 5, 24, -3, 8, 15])
    gate = Barrier(2)

    def concurrent_submit(key):
        gate.wait()
        response = submit(client, key)
        assert response.status_code == 202, response.text
        return response.json()["job_id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(concurrent_submit, (uuid4(), uuid4()))
    assert a == b
    assert training_events(output) == []
    worker(engine)
    assert client.get(f"{TRAIN}/{a}").json()["status"] == "completed"
    first, = client.get(f"{STRATEGY}/configurations").json()
    config = first["config"]
    artifact = directory / f"{first['id']}.ubj"
    original = artifact.read_bytes()
    assert config["splits"]["test"]["games"] == 2
    assert config["splits"]["training"]["games"] == 8
    assert config["coverage"]["missing_features"]["home_turnovers"] == 10
    assert "home_turnovers" not in config["feature_schema"]["columns"]
    load_xgboost_artifact(directory, UUID(first["id"]), config["artifact_checksum"])
    assert client.get(STRATEGY).json()["latest_artifact"]["id"] == first["id"]

    second_job = submit(client).json()
    worker(engine)
    second, old = client.get(f"{STRATEGY}/configurations").json()
    assert old == first and second["parent_version_id"] == first["id"]
    assert client.get(f"{TRAIN}/{second_job['job_id']}").json()["version_id"] == second["id"]

    cancel_path = f"{TRAIN}/{submit(client).json()['job_id']}"

    def cancel_during_fit(rows, settings, check_claim, budget):
        assert client.get(cancel_path).json()["status"] == "running"
        assert client.post(f"{cancel_path}/cancel").json()["status"] == "cancelled"
        check_claim()
        pytest.fail("Cancelled job retained its claim")

    with monkeypatch.context() as patch:
        patch.setattr(xgboost_training, "_bounded_fit", cancel_during_fit)
        worker(engine)
    assert client.get(cancel_path).json()["status"] == "cancelled"

    with monkeypatch.context() as patch:
        patch.setattr(xgboost_training, "FIT_BUDGET_SECONDS", 0)
        path = f"{TRAIN}/{submit(client).json()['job_id']}"
        worker(engine)
    assert client.get(path).json()["error"] == "training_timeout"

    def fail_write(*args):
        raise OSError("fixture storage failure")

    monkeypatch.setattr(xgboost_training, "write_xgboost_bytes", fail_write)
    path = f"{TRAIN}/{submit(client).json()['job_id']}"
    worker(engine)
    assert client.get(path).json()["error"] == "publication_failed"
    assert client.get(f"{STRATEGY}/configurations").json() == [second, first]
    assert sorted(p.name for p in directory.iterdir()) == sorted(f"{v['id']}.ubj" for v in (first, second))
    assert artifact.read_bytes() == original
    events = training_events(output)
    assert [event["event"] for event in events] == ["xgboost_training_started", "xgboost_training_result"] * 5
    starts = [event["attributes"] for event in events[::2]]
    results = [event["attributes"] for event in events[1::2]]
    assert len({start["operation_id"] for start in starts}) == 5
    for start, result in zip(starts, results, strict=True):
        assert start["status"] == "running"
        assert result["operation_id"] == start["operation_id"]
        assert result["job_id"] == start["job_id"]
        assert type(result["duration_ms"]) in (float, int) and result["duration_ms"] >= 0
        assert result["eligible_games"] == 10
        assert result["missing_feature_values"] == sum(config["coverage"]["missing_features"].values())
    assert starts[0]["job_id"] == a
    assert [result["status"] for result in results] == ["completed", "completed", "interrupted", "failed", "failed"]
    assert [result.get("strategy_version") for result in results] == [first["id"], second["id"], None, None, None]
    assert [result.get("reason") for result in results] == [None, None, "claim_stopped", "training_timeout", "publication_failed"]
    assert "fixture storage failure" not in output.getvalue()
