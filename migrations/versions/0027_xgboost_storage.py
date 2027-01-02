"""Register XGBoost and extend the shared statistical training lifecycle."""

from alembic import op
import sqlalchemy as sa

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def replace_checks(*, xgboost):
    model_types = "'random', 'elo', 'xgboost'" if xgboost else "'random', 'elo'"
    statuses = "'queued', 'running', 'completed', 'failed'"
    if xgboost:
        statuses += ", 'cancelled'"
    for table, name, condition in (
        ("strategies", "ck_strategies_type", f"type IN ({model_types}, 'agent')"),
        ("strategies", "ck_strategies_config",
         f"(type IN ({model_types}) AND (config IS NULL OR config = '{{}}'::jsonb)) OR "
         "(type = 'agent' AND config IS NOT NULL AND config IN "
         "('{\"profile\":\"FootballAnalysisExpert\"}'::jsonb, '{\"profile\":\"BasketballExpert\"}'::jsonb))"),
        ("elo_training_jobs", "ck_elo_training_status", f"status IN ({statuses})"),
    ):
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, condition)


def upgrade():
    replace_checks(xgboost=True)
    op.create_index("uq_strategies_xgboost", "strategies", ["type"], unique=True,
                    postgresql_where=sa.text("type = 'xgboost'"))


def downgrade():
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM strategies WHERE type = 'xgboost')
           OR EXISTS (SELECT 1 FROM elo_training_jobs WHERE status = 'cancelled') THEN
            RAISE EXCEPTION 'Cannot downgrade: retained XGBoost strategy or cancelled training job';
        END IF;
    END $$;""")
    op.drop_index("uq_strategies_xgboost", table_name="strategies")
    replace_checks(xgboost=False)
