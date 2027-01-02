"""Allow explicit XGBoost prediction skips on durable run games."""

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None

LEGACY = ("'game_not_scheduled', 'kickoff_reached', 'spread_unavailable', 'agent_unavailable', "
          "'research_failed', 'invalid_agent_decision', 'quote_changed', 'elo_missing_rating'")
XGBOOST = ("'xgboost_missing_inputs', 'xgboost_missing_artifact', 'xgboost_invalid_artifact', "
           "'xgboost_exact_tie', 'xgboost_insufficient_calibration'")


def replace_check(reasons):
    op.drop_constraint("ck_run_games_skip", "run_games", type_="check")
    op.create_check_constraint("ck_run_games_skip", "run_games", f"skip_reason IN ({reasons})")


def upgrade():
    replace_check(f"{LEGACY}, {XGBOOST}")


def downgrade():
    op.execute(f"UPDATE run_games SET skip_reason = 'spread_unavailable' WHERE skip_reason IN ({XGBOOST})")
    replace_check(LEGACY)
