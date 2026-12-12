"""Append-only forecast settlement evidence, separate from financial settlement."""
from alembic import op
import sqlalchemy as sa

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "prediction_outcomes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("prediction_id", sa.Uuid(), sa.ForeignKey("predictions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("game_status", sa.String(50), nullable=False),
        sa.Column("home_score", sa.Integer()),
        sa.Column("away_score", sa.Integer()),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("prediction_id", "revision", name="uq_prediction_outcome_revision"),
        sa.CheckConstraint("revision > 0", name="ck_prediction_outcome_revision"),
        sa.CheckConstraint("outcome IN ('unresolved', 'won', 'lost', 'pushed', 'void')", name="ck_prediction_outcome_value"),
        sa.CheckConstraint("game_status IN ('scheduled', 'in_progress', 'completed', 'canceled')", name="ck_prediction_outcome_status"),
        sa.CheckConstraint("home_score >= 0 AND away_score >= 0", name="ck_prediction_outcome_scores"),
        sa.CheckConstraint("(outcome = 'void' AND game_status = 'canceled') OR "
                           "(outcome IN ('won', 'lost', 'pushed') AND game_status = 'completed' AND home_score IS NOT NULL AND away_score IS NOT NULL) OR "
                           "(outcome = 'unresolved' AND (game_status IN ('scheduled', 'in_progress') OR "
                           "(game_status = 'completed' AND (home_score IS NULL OR away_score IS NULL))))",
                           name="ck_prediction_outcome_evidence"),
    )
    op.execute("""
        CREATE TRIGGER prediction_outcomes_immutable BEFORE UPDATE OR DELETE ON prediction_outcomes
        FOR EACH ROW EXECUTE FUNCTION protect_prediction();
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM prediction_outcomes)
            THEN RAISE EXCEPTION 'Cannot downgrade with retained forecast outcomes'; END IF;
        END $$;
    """)
    op.drop_table("prediction_outcomes")
