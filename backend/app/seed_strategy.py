"""Explicit, idempotent baseline loader; never called during app startup."""
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.dialects.postgresql import insert

from app.database import create_database_engine
from app.models import Strategy
from app.settings import Settings
from app.strategy_versions import seed_baselines

RANDOM_STRATEGY_ID = UUID("40000000-0000-4000-8000-000000000001")
AGENT_STRATEGY_ID = UUID("40000000-0000-4000-8000-000000000002")
BASKETBALL_STRATEGY_ID = UUID("40000000-0000-4000-8000-000000000003")
ELO_STRATEGY_ID = UUID("40000000-0000-4000-8000-000000000004")
XGBOOST_STRATEGY_ID = UUID("40000000-0000-4000-8000-000000000005")


def seed_xgboost_strategy(engine: Engine) -> bool:
    with engine.begin() as connection:
        result = connection.execute(insert(Strategy).values(
            id=XGBOOST_STRATEGY_ID, name="XGBoost", type="xgboost",
            description="Locally trained NCAA basketball point differential prediction.",
            is_active=True, config=None,
        ).on_conflict_do_nothing().returning(Strategy.id))
        return result.scalar_one_or_none() is not None


def seed_elo_strategy(engine: Engine) -> bool:
    with engine.begin() as connection:
        result = connection.execute(insert(Strategy).values(
            id=ELO_STRATEGY_ID, name="Elo Rating", type="elo",
            description="Locally trained, score-aware NCAA basketball spread analysis.",
            is_active=True, config=None,
        ).on_conflict_do_nothing(index_elements=[Strategy.id]).returning(Strategy.id))
        return result.scalar_one_or_none() is not None


def seed_basketball_strategy(engine: Engine) -> bool:
    with engine.begin() as connection:
        result = connection.execute(insert(Strategy).values(
            id=BASKETBALL_STRATEGY_ID, name="BasketballExpert", type="agent",
            description="Evidence-driven college basketball spread analysis with local inference and web research.",
            is_active=True, config={"profile": "BasketballExpert"},
        ).on_conflict_do_nothing(index_elements=[Strategy.id]).returning(Strategy.id))
        inserted = result.scalar_one_or_none() is not None
        seed_baselines(connection, strategy_id=BASKETBALL_STRATEGY_ID)
        return inserted


def seed_agent_strategy(engine: Engine) -> bool:
    with engine.begin() as connection:
        result = connection.execute(insert(Strategy).values(
            id=AGENT_STRATEGY_ID, name="FootballAnalysisExpert", type="agent",
            description="Evidence-driven college football spread analysis with local inference and web research.",
            is_active=True, config={"profile": "FootballAnalysisExpert"},
        ).on_conflict_do_nothing(index_elements=[Strategy.id]).returning(Strategy.id))
        inserted = result.scalar_one_or_none() is not None
        seed_baselines(connection, strategy_id=AGENT_STRATEGY_ID)
        return inserted


def seed_strategy(engine: Engine) -> bool:
    with engine.begin() as connection:
        result = connection.execute(insert(Strategy).values(
            id=RANDOM_STRATEGY_ID, name="Random Strategy", type="random",
            description="Uniform random selection from eligible stored spread selections.",
            is_active=True, config=None,
        ).on_conflict_do_nothing(index_elements=[Strategy.id]).returning(Strategy.id))
        inserted = result.scalar_one_or_none() is not None
        seed_baselines(connection, strategy_id=RANDOM_STRATEGY_ID)
        return inserted


def main():
    engine = create_database_engine(Settings())
    try:
        inserted = seed_strategy(engine)
        print(f"Random Strategy: {'inserted' if inserted else 'already exists; preserved'} ({RANDOM_STRATEGY_ID})")
        inserted = seed_agent_strategy(engine)
        print(f"FootballAnalysisExpert: {'inserted' if inserted else 'already exists; preserved'} ({AGENT_STRATEGY_ID})")
        inserted = seed_basketball_strategy(engine)
        print(f"BasketballExpert: {'inserted' if inserted else 'already exists; preserved'} ({BASKETBALL_STRATEGY_ID})")
        inserted = seed_elo_strategy(engine)
        print(f"Elo Rating: {'inserted' if inserted else 'already exists; preserved'} ({ELO_STRATEGY_ID})")
        inserted = seed_xgboost_strategy(engine)
        print(f"XGBoost: {'inserted' if inserted else 'already exists; preserved'} ({XGBOOST_STRATEGY_ID})")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
