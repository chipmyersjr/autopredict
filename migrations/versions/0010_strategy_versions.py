"""Immutable strategy snapshots; unverifiable historical runs retain null pins."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "strategy_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("strategy_id", sa.Uuid(), sa.ForeignKey("strategies.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(250), nullable=False),
        sa.Column("config", JSONB(), nullable=False),
        sa.Column("parent_version_id", sa.Uuid()),
        sa.Column("reflection_id", sa.Uuid()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("strategy_id", "version_number", name="uq_strategy_versions_number"),
        sa.UniqueConstraint("strategy_id", "id", name="uq_strategy_versions_pair"),
        sa.ForeignKeyConstraint(["strategy_id", "parent_version_id"], ["strategy_versions.strategy_id", "strategy_versions.id"], ondelete="RESTRICT", name="fk_strategy_versions_parent"),
        sa.CheckConstraint("version_number > 0", name="ck_strategy_versions_number"),
        sa.CheckConstraint("length(description) BETWEEN 1 AND 250 AND description !~ '^[[:space:]]|[[:space:]]$'", name="ck_strategy_versions_description"),
        sa.CheckConstraint("jsonb_typeof(config) = 'object'", name="ck_strategy_versions_config"),
    )
    op.create_index("ix_strategy_versions_strategy_id", "strategy_versions", ["strategy_id"])
    op.add_column("runs", sa.Column("strategy_version_id", sa.Uuid()))
    op.create_index("ix_runs_strategy_version_id", "runs", ["strategy_version_id"])
    op.create_foreign_key("fk_runs_strategy_version", "runs", "strategy_versions", ["strategy_id", "strategy_version_id"], ["strategy_id", "id"], ondelete="RESTRICT")
    op.execute("""
        CREATE FUNCTION reject_strategy_version_update() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Strategy versions are immutable' USING ERRCODE = '23514';
        END $$;
        CREATE TRIGGER strategy_versions_immutable BEFORE UPDATE ON strategy_versions
        FOR EACH ROW EXECUTE FUNCTION reject_strategy_version_update();
    """)
    from app.strategy_versions import seed_baselines
    seed_baselines(op.get_bind())


def downgrade():
    # Do not silently erase known provenance or published configuration history.
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM runs WHERE strategy_version_id IS NOT NULL)
               OR EXISTS (SELECT 1 FROM strategy_versions WHERE version_number <> 1 OR parent_version_id IS NOT NULL OR reflection_id IS NOT NULL)
            THEN RAISE EXCEPTION 'Cannot downgrade with referenced or published strategy versions';
            END IF;
        END $$;
    """)
    op.drop_constraint("fk_runs_strategy_version", "runs", type_="foreignkey")
    op.drop_index("ix_runs_strategy_version_id", table_name="runs")
    op.drop_column("runs", "strategy_version_id")
    op.drop_table("strategy_versions")
    op.execute("DROP FUNCTION reject_strategy_version_update()")
