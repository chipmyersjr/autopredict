"""Allow the registered basketball agent identity without rewriting history."""
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint("ck_strategies_config", "strategies", type_="check")
    op.create_check_constraint(
        "ck_strategies_config", "strategies",
        "(type = 'random' AND (config IS NULL OR config = '{}'::jsonb)) OR "
        "(type = 'agent' AND config IS NOT NULL AND config IN "
        "('{\"profile\":\"FootballAnalysisExpert\"}'::jsonb, "
        "'{\"profile\":\"BasketballExpert\"}'::jsonb))",
    )


def downgrade():
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM strategies
                   WHERE type = 'agent' AND config->>'profile' = 'BasketballExpert') THEN
            RAISE EXCEPTION 'Cannot downgrade: retained BasketballExpert identities';
        END IF;
    END $$;""")
    op.drop_constraint("ck_strategies_config", "strategies", type_="check")
    op.create_check_constraint(
        "ck_strategies_config", "strategies",
        "(type = 'random' AND (config IS NULL OR config = '{}'::jsonb)) OR "
        "(type = 'agent' AND config IS NOT NULL AND "
        "config = '{\"profile\":\"FootballAnalysisExpert\"}'::jsonb)",
    )
