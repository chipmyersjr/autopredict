"""Persist attached request IDs and historical job work independently of coverage."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "historical_sync_requests",
        sa.Column("league", sa.String(16), primary_key=True),
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("historical_sync_runs.id", ondelete="CASCADE"), nullable=False),
    )
    op.create_table(
        "historical_sync_work",
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("historical_sync_runs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("position", sa.Integer(), primary_key=True),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("dataset", sa.String(64), nullable=False),
        sa.Column("season", sa.Integer()),
        sa.Column("slice_key", sa.String(255), nullable=False),
        sa.Column("spec", JSONB(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("counts", JSONB(), nullable=False, server_default="{}"),
        sa.Column("error", JSONB()),
        sa.Column("checkpoint", JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade():
    op.drop_table("historical_sync_work")
    op.drop_table("historical_sync_requests")
