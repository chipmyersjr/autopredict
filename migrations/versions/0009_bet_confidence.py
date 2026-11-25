"""Save the Agent's estimated probability of covering its saved spread."""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("bets", sa.Column("confidence", sa.Integer()))
    op.create_check_constraint("ck_bets_confidence", "bets", "confidence BETWEEN 0 AND 100")


def downgrade():
    op.drop_constraint("ck_bets_confidence", "bets", type_="check")
    op.drop_column("bets", "confidence")
