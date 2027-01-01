"""Record when a pinned Elo model has no rating for a team."""

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

PREVIOUS_REASONS = ("'game_not_scheduled', 'kickoff_reached', 'spread_unavailable', "
                    "'agent_unavailable', 'research_failed', 'invalid_agent_decision', 'quote_changed'")


def replace_check(reasons):
    op.drop_constraint("ck_run_games_skip", "run_games", type_="check")
    op.create_check_constraint("ck_run_games_skip", "run_games", f"skip_reason IN ({reasons})")


def upgrade():
    replace_check(PREVIOUS_REASONS + ", 'elo_missing_rating'")


def downgrade():
    op.execute("UPDATE run_games SET skip_reason = 'spread_unavailable' WHERE skip_reason = 'elo_missing_rating'")
    replace_check(PREVIOUS_REASONS)
