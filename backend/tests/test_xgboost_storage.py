import os
import subprocess
import sys
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.elo_training import claim_next
from app.main import app
from app.model_artifacts import ModelArtifactError, load_xgboost_artifact, write_xgboost_artifact
from app.models import Run, StatisticalTrainingJob, Strategy, StrategyVersion, User
from app.seed_strategy import ELO_STRATEGY_ID, XGBOOST_STRATEGY_ID, seed_elo_strategy, seed_xgboost_strategy
from app.strategy_versions import seed_baselines


def test_upgrade_preserves_pins_and_registers_untrained_strategy(migrated_database):
    engine, config = migrated_database
    command.downgrade(config, "0026")
    seed_elo_strategy(engine)
    with Session(engine) as session, session.begin():
        user = User(email="xgboost-test@example.invalid", name="Fixture")
        version = StrategyVersion(strategy_id=ELO_STRATEGY_ID, version_number=1,
                                  description="Existing Elo version", config={"ratings": {"team": 1600}})
        session.add_all([user, version])
        session.flush()
        run = Run(user_id=user.id, strategy_id=ELO_STRATEGY_ID, strategy_version_id=version.id,
                  request_id=uuid4(), request_payload={}, starting_bankroll=100, stake_per_bet=5,
                  start_time=datetime.now(UTC))
        job = StatisticalTrainingJob(strategy_id=ELO_STRATEGY_ID, league="ncaab", settings={},
                                     status="completed", version_id=version.id)
        session.add_all([run, job])
        session.flush()
        run_id, version_id, job_id = run.id, version.id, job.id

    command.upgrade(config, "head")
    assert seed_xgboost_strategy(engine)
    assert not seed_xgboost_strategy(engine)
    with engine.begin() as connection:
        seed_baselines(connection)
    with Session(engine) as session, session.begin():
        assert session.get(Run, run_id).strategy_version_id == version_id
        assert session.get(StrategyVersion, version_id).config == {"ratings": {"team": 1600}}
        assert session.get(StatisticalTrainingJob, job_id).version_id == version_id
        assert session.scalar(select(StrategyVersion).where(StrategyVersion.strategy_id == XGBOOST_STRATEGY_ID)) is None
        session.add(StatisticalTrainingJob(strategy_id=XGBOOST_STRATEGY_ID, league="ncaab", settings={}))

    assert claim_next(engine) is None  # Elo must leave the queued XGBoost job alone.
    with Session(engine) as session, session.begin():
        query = select(StatisticalTrainingJob).where(StatisticalTrainingJob.strategy_id == XGBOOST_STRATEGY_ID)
        queued = session.scalar(query)
        assert queued.status == "queued"
        with pytest.raises(IntegrityError), session.begin_nested():
            session.add(StatisticalTrainingJob(strategy_id=XGBOOST_STRATEGY_ID, league="ncaab", settings={}))
            session.flush()
        queued.status = "cancelled"
        session.flush()
        session.add(StatisticalTrainingJob(strategy_id=XGBOOST_STRATEGY_ID, league="ncaab", settings={}))

    with Session(engine) as session, pytest.raises(IntegrityError), session.begin():
        session.add(Strategy(name="Duplicate XGBoost", type="xgboost"))

    with TestClient(app) as client:
        assert client.get("/api/ready").status_code == 200
        strategy = client.get(f"/api/strategies/{XGBOOST_STRATEGY_ID}")
        assert strategy.status_code == 200
        assert strategy.json()["type"] == "xgboost"
        listing = next(row for row in client.get("/api/strategies").json() if row["id"] == str(XGBOOST_STRATEGY_ID))
        assert all(strategy.json()[key] == value for key, value in listing.items())
        assert strategy.json()["latest_training_status"] == "queued"
        assert strategy.json()["latest_artifact"] is None
        assert client.get(f"/api/strategies/{XGBOOST_STRATEGY_ID}/configurations").json() == []


def test_native_artifact_survives_process_restart(tmp_path):
    if os.environ.get("RUN_POSTGRES_TESTS") != "1":
        pytest.importorskip("xgboost")
    from xgboost import XGBRegressor

    version_id = uuid4()
    artifact = tmp_path / f"{version_id}.ubj"
    data = [[0.0], [1.0], [2.0], [3.0]]
    model = XGBRegressor(n_estimators=2, max_depth=1, n_jobs=1, device="cpu", tree_method="hist")
    model.fit(data, [0.0, 1.0, 2.0, 3.0])
    with pytest.raises(ModelArtifactError, match="missing"):
        load_xgboost_artifact(tmp_path, version_id, "")
    checksum = write_xgboost_artifact(tmp_path, version_id, model)
    with pytest.raises(FileExistsError):
        write_xgboost_artifact(tmp_path, version_id, model)
    assert list(tmp_path.iterdir()) == [artifact]
    subprocess.run(
        [sys.executable, "-c", """
from pathlib import Path
from uuid import UUID
import sys

from app.model_artifacts import load_xgboost_artifact
from app.settings import Settings

model = load_xgboost_artifact(Settings(_env_file=None).model_artifact_dir, UUID(sys.argv[1]), sys.argv[2])
assert abs(float(model.predict([[2.0]])[0]) - float(sys.argv[3])) < 1e-6
""", str(version_id), checksum, str(float(model.predict([[2.0]])[0]))],
        env={**os.environ, "MODEL_ARTIFACT_DIR": str(tmp_path), "OMP_NUM_THREADS": "1"},
        check=True, timeout=30,
    )
    invalid = b"invalid UBJSON"
    artifact.write_bytes(invalid)
    with pytest.raises(ModelArtifactError, match="checksum mismatch"):
        load_xgboost_artifact(tmp_path, version_id, checksum)
    with pytest.raises(ModelArtifactError, match="incompatible"):
        load_xgboost_artifact(tmp_path, version_id, sha256(invalid).hexdigest())
