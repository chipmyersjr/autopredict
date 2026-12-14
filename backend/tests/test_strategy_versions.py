"""Immutable baseline and populated-upgrade acceptance, with no provider calls."""
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, DataError, IntegrityError
from sqlalchemy.orm import Session

from app.models import Run, Strategy, StrategyVersion
from app.predictors import AgentDecision, Prediction
from app.run_worker import begin_attempt, claim_next, finalize, save_attempt
from app.seed_strategy import AGENT_STRATEGY_ID, RANDOM_STRATEGY_ID, seed_agent_strategy, seed_strategy
from app.strategy_versions import PROMPT_SECTION_ORDER, baseline_config, seed_baselines
from test_runs import api, body, post, legacy_forecast_fixture
from app.schemas import AgentVersionConfig
from pydantic import ValidationError
from app.seed_strategy import BASKETBALL_STRATEGY_ID, seed_basketball_strategy


def test_basketball_baseline_sections_and_shared_defaults():
    football = baseline_config("agent", "fixture-model")
    basketball = baseline_config("agent", "fixture-model", "BasketballExpert")
    assert AgentVersionConfig.model_validate(basketball).model_dump() == basketball
    assert {k: v for k, v in basketball.items() if k != "system_prompt"} == {
        k: v for k, v in football.items() if k != "system_prompt"}
    assert tuple(basketball["system_prompt"]) == PROMPT_SECTION_ORDER
    assert basketball["system_prompt"] == {
        "role": "You are an evidence-driven college basketball analyst. Be analytical, skeptical and balanced.",
        "research": "Prioritize player availability and rotation, opponent-adjusted efficiency and pace, then the most important matchup or context gap. Consider shooting, turnovers, rebounding, free throws, venue, rest and travel when supported by evidence. Adapt follow-up searches to remaining gaps and avoid duplicate queries.",
        "evidence": "Prefer verified, timely pregame facts and independent sources. Distinguish facts, opinions and assumptions; acknowledge conflicting or missing evidence.",
        "prediction": "Compare both supplied spread selections, not just the likely winner. Consider the saved spread and supplied prices; never replace them with a searched line.",
        "confidence": "Estimate a realistic probability of covering the saved spread conditional on a decisive outcome. Account for uncertain lineups, sample size, opponent quality and missing evidence; avoid unwarranted certainty.",
        "reasoning": "Explain the key supporting factors concisely, distinguishing evidence from assumptions.",
    }
    basketball["system_prompt"]["role"] = "Changed locally"
    assert "college basketball" in baseline_config("agent", "fixture-model", "BasketballExpert")["system_prompt"]["role"]
    assert baseline_config("agent", "fixture-model", "FootballAnalysisExpert") == football
    with pytest.raises(ValueError, match="Unknown Agent profile"):
        baseline_config("agent", "fixture-model", "unknown")


def test_basketball_seed_creation_and_immutable_history(api, monkeypatch):
    client, engine, _ = api
    monkeypatch.setenv("OLLAMA_MODEL", "basketball-fixture-model")
    seed_agent_strategy(engine)
    football_before = versions(client, AGENT_STRATEGY_ID)
    random_before = versions(client)
    assert seed_basketball_strategy(engine)
    assert not seed_basketball_strategy(engine)
    original = versions(client, BASKETBALL_STRATEGY_ID)
    assert len(original) == 1 and original[0]["version_number"] == 1
    assert original[0]["config"] == baseline_config("agent", "basketball-fixture-model", "BasketballExpert")
    with Session(engine) as session:
        identity = session.get(Strategy, BASKETBALL_STRATEGY_ID)
        assert identity.name == "BasketballExpert" and identity.is_active
        assert identity.config == {"profile": "BasketballExpert"}
        assert len(session.scalars(select(Strategy).where(
            Strategy.config == {"profile": "BasketballExpert"})).all()) == 1
    successor = {**original[0]["config"], "temperature": 0.4}
    assert publish(client, original[0], config=successor).status_code == 201
    before = versions(client, BASKETBALL_STRATEGY_ID)
    monkeypatch.setenv("OLLAMA_MODEL", "changed-fixture-model")
    assert not seed_basketball_strategy(engine)
    assert not seed_agent_strategy(engine)
    assert not seed_strategy(engine)
    with engine.begin() as connection:
        seed_baselines(connection)
    assert versions(client, BASKETBALL_STRATEGY_ID) == before
    assert before[-1] == original[0]
    assert versions(client, AGENT_STRATEGY_ID) == football_before
    assert versions(client) == random_before
    response = client.post("/api/strategies", json=dict(
        name="API basketball", type="agent", config={"profile": "BasketballExpert"}))
    assert response.status_code == 201, response.text
    created = versions(client, UUID(response.json()["id"]))
    assert len(created) == 1
    expected = baseline_config("agent", "changed-fixture-model", "BasketballExpert")
    assert created[0]["config"] == expected
    with Session(engine) as session:
        identity = Strategy(name="ORM basketball", type="agent", is_active=True,
                            config={"profile": "BasketballExpert"})
        session.add(identity)
        session.commit()
        snapshot = session.scalar(select(StrategyVersion).where(StrategyVersion.strategy_id == identity.id))
        assert snapshot.version_number == 1 and snapshot.config == expected


@pytest.mark.parametrize("field,value", [
    ("max_searches_per_game", -1), ("max_searches_per_game", 11),
    ("max_searches_per_game", True), ("max_searches_per_run", 901),
    ("max_searches_per_run", -1), ("min_confidence", 101),
    ("min_confidence", "50"), ("max_iterations", 0), ("max_iterations", 11),
    ("temperature", -0.1), ("temperature", float("nan")),
    ("reflection_temperature", 3), ("reflection_model", " "),
    ("model", ""), ("reflection_prompt", " "),
    ("prompt_assembly_revision", "unknown"), ("probability_contract_revision", "legacy"),
    ("api_key", "fake-key"), ("system_prompt", {"role": "incomplete"}),
])
def test_version_config_rejects_unsupported_fields(field, value):
    with pytest.raises(ValidationError):
        AgentVersionConfig.model_validate({**baseline_config("agent", "fixture-model"), field: value})


def test_version_config_full_and_zero_budget():
    config = baseline_config("agent", "fixture-model")
    config.update(max_searches_per_game=0, max_searches_per_run=0, max_iterations=1)
    assert AgentVersionConfig.model_validate(config).model_dump() == config
    for field in config:
        with pytest.raises(ValidationError):
            AgentVersionConfig.model_validate({k: v for k, v in config.items() if k != field})


def versions(client, strategy=RANDOM_STRATEGY_ID):
    response = client.get(f"/api/strategies/{strategy}/versions")
    assert response.status_code == 200, response.text
    # Publication/pinning assertions compare immutable metadata; evaluation is
    # live owner-scoped data, covered by test_evaluation.
    return [{key: value for key, value in row.items() if key != 'evaluation'}
            for row in response.json()]


def publish(client, latest, **changes):
    payload = dict(description="  Published configuration  ", config=latest["config"],
                   expected_latest_id=latest["id"])
    payload.update(changes)
    return client.post(f"/api/strategies/{latest['strategy_id']}/versions", json=payload)


@pytest.mark.parametrize("agent", [False, True])
def test_publish_pin_replay_and_historical_copy(api, agent):
    client, engine, games = api
    if agent:
        seed_agent_strategy(engine)
    strategy = AGENT_STRATEGY_ID if agent else RANDOM_STRATEGY_ID
    baseline = versions(client, strategy)[0]
    payload = {**body(games), "strategy_id": str(strategy)}
    key = uuid4()
    original = post(client, payload, key).json()["run"]
    assert original["strategy_version_id"] == baseline["id"]
    assert original["strategy_version"] == baseline
    saved = publish(client, baseline)
    assert saved.status_code == 201, saved.text
    successor = saved.json()
    assert successor["version_number"] == 2
    assert successor["description"] == "Published configuration"
    assert post(client, payload, key).json()["run"] == original
    latest_run = post(client, payload).json()["run"]
    assert latest_run["strategy_version_id"] == successor["id"]
    historical_payload = {**payload, "strategy_version_id": baseline["id"]}
    historical_key = uuid4()
    historical = post(client, historical_payload, historical_key).json()["run"]
    assert historical["strategy_version_id"] == baseline["id"]
    copied = publish(client, successor, config=baseline["config"], parent_version_id=baseline["id"])
    assert copied.status_code == 201, copied.text
    assert copied.json()["version_number"] == 3
    assert copied.json()["parent_version_id"] == baseline["id"]
    assert copied.json()["config"] == baseline["config"]
    assert post(client, historical_payload, historical_key).json()["run"] == historical
    assert post(client, {**historical_payload, "strategy_version_id": successor["id"]}, historical_key).status_code == 409
    assert client.get(f"/api/runs/{original['id']}").json() == original
    assert any(run == original for run in client.get("/api/runs").json())
    assert versions(client, strategy)[-1] == baseline


def test_publication_validation_and_reference_pairing(api):
    client, engine, games = api
    seed_agent_strategy(engine)
    random = versions(client)[0]
    agent = versions(client, AGENT_STRATEGY_ID)[0]
    assert publish(client, random, config=agent["config"]).status_code == 422
    for changes in (dict(description=" "), dict(description="x" * 251),
                    dict(expected_latest_id=str(uuid4())), dict(expected_latest_id=agent["id"]),
                    dict(parent_version_id=agent["id"]), dict(parent_version_id=str(uuid4()))):
        assert publish(client, random, **changes).status_code == 422
    assert publish(client, agent, config={}).status_code == 422
    assert publish(client, agent, config={**agent["config"], "temperature": 3}).status_code == 422
    assert publish(client, random).status_code == 201
    assert publish(client, random).status_code == 409
    for reference in (agent["id"], str(uuid4())):
        assert post(client, {**body(games), "strategy_version_id": reference}).status_code == 422
    assert client.get(f"/api/strategies/{uuid4()}/versions").status_code == 404
    assert len(versions(client)) == 2


def test_racing_publishers_and_default_run_pin(api):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    client, engine, games = api
    baseline = versions(client)[0]
    barrier = Barrier(3)
    def save():
        barrier.wait(timeout=10)
        return publish(client, baseline)
    def create():
        barrier.wait(timeout=10)
        return post(client, body(games))
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(save), pool.submit(save), pool.submit(create)]
        first, second, created = [future.result(timeout=20) for future in futures]
    assert sorted([first.status_code, second.status_code]) == [201, 409]
    assert created.status_code == 201, created.text
    history = versions(client)
    assert [v["version_number"] for v in history] == [2, 1]
    pin = created.json()["run"]["strategy_version_id"]
    assert pin in {v["id"] for v in history}
    assert created.json()["run"]["strategy_version"] == next(v for v in history if v["id"] == pin)


def test_unpinned_active_legacy_run_replay_and_execution(api):
    from test_runs import drain
    client, engine, games = api
    payload, key = body(games), uuid4()
    accepted = post(client, payload, key).json()["run"]
    with engine.begin() as connection:
        legacy_forecast_fixture(connection)
        connection.execute(text("UPDATE runs SET strategy_version_id=NULL WHERE id=:id"),
                           dict(id=UUID(accepted["id"])))
    baseline = versions(client)[0]
    assert publish(client, baseline).status_code == 201
    replay = post(client, payload, key)
    assert replay.status_code == 200
    assert replay.json()["run"]["strategy_version_id"] is None
    assert replay.json()["run"]["strategy_version"] is None
    drain(engine)
    finished = post(client, payload, key).json()["run"]
    assert finished["strategy_version_id"] is None
    assert finished["execution_status"] == "completed"
    assert finished["bet_count"] == 4


@pytest.mark.parametrize("published", [False, True])
def test_downgrade_retains_known_version_history(api, migrated_database, published):
    client, engine, games = api
    _, config = migrated_database
    baseline = versions(client)[0]
    if published:
        assert publish(client, baseline).status_code == 201
    else:
        assert post(client, body(games)).status_code == 201
    with pytest.raises(DBAPIError, match="Cannot downgrade with referenced or published strategy versions"):
        command.downgrade(config, "0009")
    assert versions(client)[0]["version_number"] == (2 if published else 1)
    command.check(config)


def test_configuration_history_survives_unavailable_evaluation(api, monkeypatch):
    client, _, _ = api
    def unavailable(*args):
        raise AssertionError("Configuration must not evaluate historical observations")
    monkeypatch.setattr("app.routes.observations", unavailable)
    response = client.get(f"/api/strategies/{RANDOM_STRATEGY_ID}/configurations")
    assert response.status_code == 200
    assert response.json()[0]["config"] == {}
    assert "evaluation" not in response.json()[0]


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
    # Model a pre-version Run explicitly; downgrade must never erase a known pin.
    with engine.begin() as connection:
        legacy_forecast_fixture(connection)
        connection.execute(text("UPDATE runs SET strategy_version_id=NULL WHERE id=:id"),
                           dict(id=UUID(run_id)))
    before_run = client.get(f"/api/runs/{run_id}").json()
    before_bets = client.get(f"/api/runs/{run_id}/bets").json()
    assert before_bets
    command.downgrade(config, "0009")
    with engine.connect() as connection:
        old_runs = connection.execute(text("SELECT to_jsonb(r) FROM runs r ORDER BY id")).scalars().all()
        before = connection.execute(text("SELECT * FROM bets ORDER BY id")).mappings().all()
    command.upgrade(config, "head")
    command.check(config)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT to_jsonb(r) - 'strategy_version_id' FROM runs r ORDER BY id")).scalars().all() == old_runs
        after = connection.execute(text("SELECT * FROM bets ORDER BY id")).mappings().all()
        assert all(row['prediction_id'] is None for row in after)
        assert [{k: v for k, v in row.items() if k != 'prediction_id'} for row in after] == before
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
