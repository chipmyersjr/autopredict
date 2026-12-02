"""Retain immutable human review decisions separately from frozen worker output."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("reflection_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("reflection_id", sa.Uuid(), sa.ForeignKey("reflections.id"), nullable=False, unique=True),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("request_payload", JSONB(), nullable=False),
        sa.Column("approval_version_id", sa.Uuid(), sa.ForeignKey("strategy_versions.id"), unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("(action = 'approved' AND approval_version_id IS NOT NULL) OR "
                           "(action = 'rejected' AND approval_version_id IS NULL)", name="ck_review_action"))
    op.execute("""CREATE TRIGGER reflection_reviews_immutable BEFORE UPDATE OR DELETE
        ON reflection_reviews FOR EACH ROW EXECUTE FUNCTION protect_prediction();""")


def downgrade():
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM reflection_reviews)
        THEN RAISE EXCEPTION 'Retained reflection reviews'; END IF; END $$;""")
    op.drop_table("reflection_reviews")
