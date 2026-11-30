"""Immutable baseline and populated-upgrade acceptance, with no provider calls."""
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import select, text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from app.models import Run, StrategyVersion
from app.predictors import AgentDecision, Prediction
from app.run_worker import begin_attempt, claim_next, finalize, save_attempt
from app.seed_strategy import AGENT_STRATEGY_ID, RANDOM_STRATEGY_ID, seed_agent_strategy, seed_strategy
from app.strategy_versions import PROMPT_SECTION_ORDER, baseline_config, seed_baselines
from test_runs import api, body, post


def test_complete_independent_baseline():
    config = baseline_config("agent", "fixture-local-model")
    assert config["model"] == config["reflection_model"] == "fixture-local-model"
    assert config["temperature"] == config["reflection_temperature"] == 0.2
    assert config["max_searches_per_game"] == 3
    assert config["max_searches_per_run"] is None
    assert config["min_confidence"] == 0 and config["max_iterations"] == 10
    assert tuple(config["system_prompt"]) == PROMPT_SECTION_ORDER
    assert all(value.strip() for value in config["system_prompt"].values())
    assert config["prompt_assembly_revision"] and config["probability_contract_revision"]
    assert config["reflection_prompt"].strip()
    config["model"] = "changed"
    config["temperature"] = 1
    assert config["reflection_model"] == "fixture-local-model"
    assert config["reflection_temperature"] == 0.2
    assert baseline_config("random", "unused") == {}


def test_seed_and_new_strategy_baselines(api, monkeypatch):
    client, engine, _ = api
    monkeypatch.setenv("OLLAMA_MODEL", "configured-fixture-model")
    assert seed_agent_strategy(engine)
    assert not seed_agent_strategy(engine)
    assert not seed_strategy(engine)
    with Session(engine) as session:
        baseline = session.scalar(select(StrategyVersion).where(StrategyVersion.strategy_id == AGENT_STRATEGY_ID))
        original = (baseline.id, baseline.config, baseline.created_at)
        assert baseline.config == baseline_config("agent", "configured-fixture-model")
    monkeypatch.setenv("OLLAMA_MODEL", "another-local-model")
    with engine.begin() as connection:
        seed_baselines(connection)
    for kind in ("agent", "random"):
        response = client.post("/api/strategies", json=dict(
            name="New " + kind, type=kind,
            config={"profile": "FootballAnalysisExpert"} if kind == "agent" else None))
        assert response.status_code == 201, response.text
        with Session(engine) as session:
            version = session.scalar(select(StrategyVersion).where(
                StrategyVersion.strategy_id == UUID(response.json()["id"])))
            assert version.version_number == 1 and version.description.strip()
            assert version.config == baseline_config(kind, "another-local-model")
    with Session(engine) as session:
        baseline = session.get(StrategyVersion, original[0])
        assert (baseline.id, baseline.config, baseline.created_at) == original
        assert len(session.scalars(select(StrategyVersion)).all()) == 4


@pytest.mark.parametrize("agent", [False, True])
def test_populated_upgrade_preserves_legacy_run_and_bets(api, migrated_database, agent):
    client, engine, games = api
    _, config = migrated_database
    if agent:
        seed_agent_strategy(engine)
    payload = body(games)
    if agent:
        payload["strategy_id"] = str(AGENT_STRATEGY_ID)
    run_id = post(client, payload).json()["run"]["id"]
    claim = claim_next(engine)
    while (work := begin_attempt(engine, claim)) is not None:
        row_id, value, *_ = work
        decision = (AgentDecision if agent else Prediction)(
            selection_id=value.selections[0].selection_id,
            confidence=65 if agent else None,
            reasoning="Saved fixture evidence supports this spread." if agent else None)
        save_attempt(engine, claim, row_id, prediction=decision)
    assert finalize(engine, claim)
    before_run = client.get(f"/api/runs/{run_id}").json()
    before_bets = client.get(f"/api/runs/{run_id}/bets").json()
    assert before_bets
    command.downgrade(config, "0009")
    with engine.connect() as connection:
        before = connection.execute(text("SELECT * FROM bets ORDER BY id")).all()
    command.upgrade(config, "head")
    command.check(config)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT * FROM bets ORDER BY id")).all() == before
    with Session(engine) as session:
        assert session.get(Run, UUID(run_id)).strategy_version_id is None
        assert len(session.scalars(select(StrategyVersion)).all()) == (2 if agent else 1)
    assert client.get(f"/api/runs/{run_id}").json() == before_run
    assert client.get(f"/api/runs/{run_id}/bets").json() == before_bets
    with engine.begin() as connection:
        seed_baselines(connection)
    assert not seed_strategy(engine)
    if agent:
        assert not seed_agent_strategy(engine)


def test_database_constraints_and_referenced_retention(api):
    client, engine, games = api
    seed_agent_strategy(engine)
    run_id = UUID(post(client, body(games)).json()["run"]["id"])
    with Session(engine) as session:
        random = session.scalar(select(StrategyVersion).where(StrategyVersion.strategy_id == RANDOM_STRATEGY_ID))
        agent = session.scalar(select(StrategyVersion).where(StrategyVersion.strategy_id == AGENT_STRATEGY_ID))
        random_id, agent_id = random.id, agent.id
    with engine.begin() as connection:
        invalid = [
            ("UPDATE strategy_versions SET description='Changed' WHERE id=:id", dict(id=random_id)),
            ("UPDATE strategy_versions SET config='{}'::jsonb WHERE id=:id", dict(id=agent_id)),
            ("UPDATE strategy_versions SET version_number=2 WHERE id=:id", dict(id=random_id)),
            ("UPDATE runs SET strategy_version_id=:version WHERE id=:id", dict(id=run_id, version=agent_id)),
            ("UPDATE runs SET strategy_version_id=:version WHERE id=:id", dict(id=run_id, version=uuid4())),
        ]
        for statement, params in invalid:
            with pytest.raises(IntegrityError), connection.begin_nested():
                connection.execute(text(statement), params)
        connection.execute(text("UPDATE runs SET strategy_version_id=:version WHERE id=:id"),
                           dict(version=random_id, id=run_id))
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(text("DELETE FROM strategy_versions WHERE id=:id"), dict(id=random_id))
    for overrides in (
        dict(version_number=1), dict(version_number=0), dict(description=" "),
        dict(description=" padded "), dict(description="\tpadded"), dict(description="x" * 251),
        dict(parent_version_id=agent_id), dict(config=[]),
    ):
        with Session(engine) as session:
            values = dict(strategy_id=RANDOM_STRATEGY_ID, version_number=2,
                          description="Successor", config={})
            values.update(overrides)
            session.add(StrategyVersion(**values))
            with pytest.raises((IntegrityError, DataError)):
                session.commit()
    # Parent references also retain their immutable source, without a Run pin.
    with Session(engine) as session:
        session.add(StrategyVersion(strategy_id=AGENT_STRATEGY_ID, version_number=2,
            description="Copied baseline", config=baseline_config("agent", "fixture-model"),
            parent_version_id=agent_id))
        session.commit()
    with engine.begin() as connection:
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(text("DELETE FROM strategy_versions WHERE id=:id"), dict(id=agent_id))
