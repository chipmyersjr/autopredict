"""Durable frozen reflection jobs and deduplicated analytical evidence."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def stamps():
    return [sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
            for name in ("created_at", "updated_at")]


def upgrade():
    op.create_table("reflections",
        sa.Column("id", sa.Uuid(), primary_key=True), *stamps(),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("strategy_id", sa.Uuid(), sa.ForeignKey("strategies.id"), nullable=False),
        sa.Column("source_run_id", sa.Uuid(), sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("base_version_id", sa.Uuid(), sa.ForeignKey("strategy_versions.id"), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("request_payload", JSONB(), nullable=False),
        sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("owner_token", sa.Uuid()),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("result", JSONB()), sa.Column("error", sa.String(100)),
        sa.UniqueConstraint("user_id", "request_id", name="uq_reflection_request"),
        sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'failed')", name="ck_reflection_status"),
        sa.CheckConstraint("attempts BETWEEN 0 AND 2", name="ck_reflection_attempts"),
        sa.CheckConstraint("(status = 'running') = (owner_token IS NOT NULL AND lease_expires_at IS NOT NULL)", name="ck_reflection_owner"))
    op.create_table("reflection_themes",
        sa.Column("id", sa.Uuid(), primary_key=True), *stamps(),
        sa.Column("strategy_id", sa.Uuid(), sa.ForeignKey("strategies.id"), nullable=False),
        sa.Column("name", sa.String(160), nullable=False), sa.Column("aliases", JSONB(), nullable=False),
        sa.UniqueConstraint("strategy_id", "name", name="uq_reflection_theme_name"))
    op.create_table("reflection_evidence",
        sa.Column("id", sa.Uuid(), primary_key=True), *stamps(),
        sa.Column("theme_id", sa.Uuid(), sa.ForeignKey("reflection_themes.id"), nullable=False),
        sa.Column("reflection_id", sa.Uuid(), sa.ForeignKey("reflections.id"), nullable=False),
        sa.Column("run_game_id", sa.Uuid(), sa.ForeignKey("run_games.id"), nullable=False),
        sa.Column("revision_key", sa.String(64), nullable=False), sa.Column("evidence", JSONB(), nullable=False),
        sa.UniqueConstraint("theme_id", "run_game_id", "revision_key", name="uq_reflection_evidence"))
    op.execute("""
        CREATE FUNCTION protect_reflection() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'Retained reflection'; END IF;
          IF OLD.status IN ('completed', 'failed') OR
             (NEW.user_id, NEW.strategy_id, NEW.source_run_id, NEW.base_version_id,
              NEW.request_id, NEW.request_payload, NEW.snapshot, NEW.fingerprint)
             IS DISTINCT FROM
             (OLD.user_id, OLD.strategy_id, OLD.source_run_id, OLD.base_version_id,
              OLD.request_id, OLD.request_payload, OLD.snapshot, OLD.fingerprint)
          THEN RAISE EXCEPTION 'Immutable reflection evidence'; END IF;
          RETURN NEW;
        END $$;
        CREATE TRIGGER reflections_immutable BEFORE UPDATE OR DELETE ON reflections
        FOR EACH ROW EXECUTE FUNCTION protect_reflection();
        CREATE TRIGGER reflection_evidence_immutable BEFORE UPDATE OR DELETE ON reflection_evidence
        FOR EACH ROW EXECUTE FUNCTION protect_prediction();
    """)


def downgrade():
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM reflections) THEN RAISE EXCEPTION 'Retained reflections'; END IF; END $$;")
    op.drop_table("reflection_evidence")
    op.drop_table("reflection_themes")
    op.drop_table("reflections")
    op.execute("DROP FUNCTION protect_reflection()")
