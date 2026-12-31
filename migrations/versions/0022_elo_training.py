"""Add durable Elo training and allow the shared Elo strategy."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def strategy_constraints(*, elo):
    random_types = "type IN ('random', 'elo')" if elo else "type = 'random'"
    types = "'random', 'agent', 'elo'" if elo else "'random', 'agent'"
    op.drop_constraint("ck_strategies_type", "strategies", type_="check")
    op.drop_constraint("ck_strategies_config", "strategies", type_="check")
    op.create_check_constraint("ck_strategies_type", "strategies", f"type IN ({types})")
    op.create_check_constraint(
        "ck_strategies_config", "strategies",
        f"({random_types} AND (config IS NULL OR config = '{{}}'::jsonb)) OR "
        "(type = 'agent' AND config IS NOT NULL AND config IN "
        "('{\"profile\":\"FootballAnalysisExpert\"}'::jsonb, "
        "'{\"profile\":\"BasketballExpert\"}'::jsonb))",
    )


def upgrade():
    strategy_constraints(elo=True)
    op.create_index("uq_strategies_elo", "strategies", ["type"], unique=True,
                    postgresql_where=sa.text("type = 'elo'"))
    op.create_table(
        "elo_training_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("strategy_id", sa.Uuid(), sa.ForeignKey("strategies.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("league", sa.String(16), nullable=False),
        sa.Column("settings", JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("snapshot", JSONB()),
        sa.Column("owner_token", sa.Uuid()),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("version_id", sa.Uuid()),
        sa.Column("error", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("strategy_id", "id", name="uq_elo_training_jobs_pair"),
        sa.ForeignKeyConstraint(["strategy_id", "version_id"], ["strategy_versions.strategy_id", "strategy_versions.id"],
                                name="fk_elo_training_version"),
        sa.CheckConstraint("league = 'ncaab'", name="ck_elo_training_league"),
        sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'failed')", name="ck_elo_training_status"),
        sa.CheckConstraint("(status = 'running') = (owner_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
                           name="ck_elo_training_owner"),
        sa.CheckConstraint("(status = 'completed') = (version_id IS NOT NULL)", name="ck_elo_training_version"),
    )
    op.create_index("uq_elo_training_active", "elo_training_jobs", ["strategy_id"], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))
    op.create_table(
        "elo_training_requests",
        sa.Column("strategy_id", sa.Uuid(), primary_key=True),
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["strategy_id", "job_id"], ["elo_training_jobs.strategy_id", "elo_training_jobs.id"],
                                name="fk_elo_training_request_job", ondelete="CASCADE"),
    )


def downgrade():
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM strategies WHERE type = 'elo') THEN
            RAISE EXCEPTION 'Cannot downgrade: retained Elo strategy';
        END IF;
    END $$;""")
    op.drop_table("elo_training_requests")
    op.drop_table("elo_training_jobs")
    op.drop_index("uq_strategies_elo", table_name="strategies")
    strategy_constraints(elo=False)
