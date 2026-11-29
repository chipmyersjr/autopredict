"""Bound research across each game's attempts."""
from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("run_games", sa.Column("search_calls", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    op.drop_column("run_games", "search_calls")
