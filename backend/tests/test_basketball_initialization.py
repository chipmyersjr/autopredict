"""Standard seed and retained-data upgrade acceptance on disposable PostgreSQL."""
from uuid import UUID

from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from app.database import migration_head
from app.main import app
from app.predictors import AgentDecision, Prediction
from app.run_worker import begin_attempt, claim_next, finalize, save_attempt
from app.seed_strategy import (
    AGENT_STRATEGY_ID, BASKETBALL_STRATEGY_ID, ELO_STRATEGY_ID, RANDOM_STRATEGY_ID,
    XGBOOST_STRATEGY_ID,
    main as seed_main, seed_agent_strategy,
)
from app.seed_user import main as seed_user_main
from app.strategy_versions import baseline_config
from test_migrations import HISTORICAL_TABLES
from test_runs import api, body, post
from test_strategy_versions import publish, versions


def snapshot(engine, tables):
    # Tables are fixed test-owned names, never caller input. Include timestamps,
    # version pins, saved quotes and forecasts, not just row counts.
    with engine.connect() as connection:
        return {table: connection.execute(text(
            f"SELECT to_jsonb(t) FROM {table} t ORDER BY id"
        )).scalars().all() for table in tables}


def assert_seeded_api(client, model):
    response = client.get("/api/strategies")
    assert response.status_code == 200, response.text
    rows = {row["id"]: row for row in response.json()}
    assert set(rows) == {str(RANDOM_STRATEGY_ID), str(AGENT_STRATEGY_ID), str(BASKETBALL_STRATEGY_ID),
                         str(ELO_STRATEGY_ID), str(XGBOOST_STRATEGY_ID)}
    # Same identity envelope consumed by the existing frontend API client.
    assert set(rows[str(BASKETBALL_STRATEGY_ID)]) == set(rows[str(AGENT_STRATEGY_ID)])
    basketball = rows[str(BASKETBALL_STRATEGY_ID)]
    assert basketball["name"] == "BasketballExpert"
    assert basketball["type"] == "agent" and basketball["is_active"]
    assert basketball["config"] == {"profile": "BasketballExpert"}
    baseline, = versions(client, BASKETBALL_STRATEGY_ID)
    assert baseline["version_number"] == 1
    assert baseline["config"] == baseline_config("agent", model, "BasketballExpert")
    assert rows[str(ELO_STRATEGY_ID)]["type"] == "elo"
    assert versions(client, ELO_STRATEGY_ID) == []
    xgboost = rows[str(XGBOOST_STRATEGY_ID)]
    assert xgboost["name"] == "XGBoost"
    assert xgboost["type"] == "xgboost" and xgboost["is_active"]
    assert versions(client, XGBOOST_STRATEGY_ID) == []
    assert client.get("/api/ready").json() == {"status": "ready"}


def test_fresh_standard_strategy_initialization(migrated_database, monkeypatch):
    engine, config = migrated_database
    monkeypatch.setenv("OLLAMA_MODEL", "initialization-fixture")
    monkeypatch.setattr("app.main.create_database_engine", lambda _: engine)
    # Standard initialization also provisions the local simulation user, which
    # version-history evaluation requires even before any Runs exist.
    seed_user_main()
    seed_main()  # The actual standard CLI entry point, not individual seed helpers.
    before = snapshot(engine, ("users", "strategies", "strategy_versions"))
    seed_user_main()
    seed_main()
    assert snapshot(engine, before) == before
    command.check(config)
    with TestClient(app) as client:
        assert_seeded_api(client, "initialization-fixture")


def test_prior_schema_upgrade_and_seed_preserve_history(api, migrated_database, monkeypatch):
    client, engine, games = api
    _, config = migrated_database
    seed_agent_strategy(engine)
    saved_runs = []
    for strategy in (RANDOM_STRATEGY_ID, AGENT_STRATEGY_ID):
        baseline = versions(client, strategy)[0]
        assert publish(client, baseline).status_code == 201
        response = post(client, {**body(games), "strategy_id": str(strategy)})
        assert response.status_code == 201, response.text
        run_id = response.json()["run"]["id"]
        claim = claim_next(engine)
        assert claim is not None
        while (work := begin_attempt(engine, claim)) is not None:
            row_id, value, *_ = work
            decision = (AgentDecision(
                selection_id=value.selections[0].selection_id, confidence=65,
                reasoning="Controlled pregame evidence supports the saved spread.",
            ) if strategy == AGENT_STRATEGY_ID else Prediction(
                selection_id=value.selections[0].selection_id))
            save_attempt(engine, claim, row_id, prediction=decision)
        assert finalize(engine, claim)
        run = client.get(f"/api/runs/{run_id}").json()
        assert run["execution_status"] == "completed"
        bets = client.get(f"/api/runs/{run_id}/bets").json()
        assert bets
        saved_runs.append((run_id, run, bets))
    # Populate via the current application, then exercise the prior schema
    # using retained rows before upgrading and reading them with the new ORM.
    command.downgrade(config, "0016")
    assert client.get("/api/ready").status_code == 503
    tables_before = set(inspect(engine).get_table_names())
    retained = snapshot(engine, (
        "strategies", "strategy_versions", "runs", "run_games", "bets", "predictions",
    ))
    command.upgrade(config, "head")
    assert set(inspect(engine).get_table_names()) == tables_before | HISTORICAL_TABLES
    assert snapshot(engine, retained) == retained
    monkeypatch.setenv("OLLAMA_MODEL", "upgrade-fixture")
    seed_main()
    assert_seeded_api(client, "upgrade-fixture")
    # Retain the first basketball V1 even if configured defaults later change.
    initialized = snapshot(engine, retained)
    monkeypatch.setenv("OLLAMA_MODEL", "later-fixture")
    seed_main()
    assert snapshot(engine, retained) == initialized
    for table, rows in retained.items():
        assert all(row in initialized[table] for row in rows)
    for run_id, run, bets in saved_runs:
        assert client.get(f"/api/runs/{run_id}").json() == run
        assert client.get(f"/api/runs/{run_id}/bets").json() == bets
        assert UUID(run["strategy_version_id"])
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == migration_head()
    assert client.get("/api/ready").status_code == 200
    command.check(config)
