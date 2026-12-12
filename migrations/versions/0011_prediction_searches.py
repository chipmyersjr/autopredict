"""Durable prediction-time research reservations and permitted evidence."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("prediction_searches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("run_game_id", sa.Uuid(), sa.ForeignKey("run_games.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("execution_attempt_id", sa.Uuid(), nullable=False),
        sa.Column("search_number", sa.Integer(), nullable=False),
        sa.Column("query", sa.String(500), nullable=False),
        sa.Column("research_purpose", sa.String(160), nullable=False),
        sa.Column("reserved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("executed_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(20), server_default="reserved", nullable=False),
        sa.Column("results", JSONB(), nullable=False),
        sa.Column("evidence_complete", sa.Boolean(), server_default="false", nullable=False),
        sa.UniqueConstraint("execution_attempt_id", "search_number", name="uq_prediction_search_number"),
        sa.CheckConstraint("search_number > 0", name="ck_prediction_search_number"),
        sa.CheckConstraint("status IN ('reserved', 'unknown', 'successful', 'empty', 'failed')", name="ck_prediction_search_status"),
        sa.CheckConstraint("length(query) BETWEEN 1 AND 500 AND length(research_purpose) BETWEEN 1 AND 160", name="ck_prediction_search_text"),
        sa.CheckConstraint("jsonb_typeof(results) = 'array' AND jsonb_array_length(results) <= 5", name="ck_prediction_search_results"),
    )
    op.create_index("ix_prediction_searches_run_game_id", "prediction_searches", ["run_game_id"])
    op.execute("""
        CREATE FUNCTION protect_prediction_search() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'Search evidence cannot be deleted';
            END IF;
            IF OLD.status NOT IN ('reserved', 'unknown')
               OR (OLD.status = 'reserved' AND (NEW.status <> 'unknown' OR NEW.executed_at IS NULL
                   OR NEW.completed_at IS NOT NULL OR NEW.results <> '[]'::jsonb OR NEW.evidence_complete))
               OR (OLD.status = 'unknown' AND (NEW.status NOT IN ('successful', 'empty', 'failed')
                   OR NEW.completed_at IS NULL))
               OR (to_jsonb(NEW) - ARRAY['status','executed_at','completed_at','results','evidence_complete'])
                  IS DISTINCT FROM
                  (to_jsonb(OLD) - ARRAY['status','executed_at','completed_at','results','evidence_complete'])
               OR (OLD.executed_at IS NOT NULL AND NEW.executed_at IS DISTINCT FROM OLD.executed_at)
            THEN RAISE EXCEPTION 'Search evidence is immutable'; END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER prediction_searches_immutable BEFORE UPDATE OR DELETE ON prediction_searches
        FOR EACH ROW EXECUTE FUNCTION protect_prediction_search();
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM prediction_searches)
            THEN RAISE EXCEPTION 'Cannot downgrade with retained search evidence'; END IF;
        END $$;
    """)
    op.drop_table("prediction_searches")
    op.execute("DROP FUNCTION protect_prediction_search()")
