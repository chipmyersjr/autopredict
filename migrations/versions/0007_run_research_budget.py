"""Track search reservations and provider stops across worker restarts."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("strategies", sa.Column("brave_daily_usage", JSONB(), nullable=False, server_default="{}"))
    op.add_column("runs", sa.Column("search_calls", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("runs", sa.Column("research_stop_message", sa.String(255)))


def downgrade():
    op.drop_column("strategies", "brave_daily_usage")
    op.drop_column("runs", "research_stop_message")
    op.drop_column("runs", "search_calls")
