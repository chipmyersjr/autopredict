"""Retain final accepted and abstained forecasts independently of Bets."""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "predictions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("run_game_id", sa.Uuid(), sa.ForeignKey("run_games.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("execution_attempt_id", sa.Uuid(), nullable=False),
        sa.Column("disposition", sa.String(20), nullable=False),
        sa.Column("effective_model", sa.String(200)),
        sa.Column("prompt_assembly_revision", sa.String(50)),
        sa.Column("probability_contract_revision", sa.String(50)),
        sa.Column("selection_id", sa.Uuid(), sa.ForeignKey("selections.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("market_id", sa.Uuid(), sa.ForeignKey("markets.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("side", sa.String(100), nullable=False),
        sa.Column("line", sa.Numeric(10, 2), nullable=False),
        sa.Column("price", sa.Numeric(10, 4), nullable=False),
        sa.Column("confidence", sa.Integer()),
        sa.Column("reasoning", sa.String(1000)),
        sa.Column("home_team", sa.String(255), nullable=False),
        sa.Column("away_team", sa.String(255), nullable=False),
        sa.Column("kickoff_at_prediction", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observation_id", sa.Uuid()),
        sa.Column("bookmaker", sa.String(255)),
        sa.Column("source_timestamp", sa.DateTime(timezone=True)),
        sa.Column("fetched_at", sa.DateTime(timezone=True)),
        sa.Column("predicted_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("run_game_id", name="uq_predictions_run_game"),
        sa.CheckConstraint("disposition IN ('accepted', 'abstained')", name="ck_predictions_disposition"),
        sa.CheckConstraint("confidence BETWEEN 0 AND 100", name="ck_predictions_confidence"),
        sa.CheckConstraint("price > 1 AND price < 'Infinity'::numeric AND line > '-Infinity'::numeric AND line < 'Infinity'::numeric", name="ck_predictions_quote"),
        sa.CheckConstraint("reasoning IS NULL OR (length(reasoning) BETWEEN 1 AND 1000 AND reasoning !~ '^[[:space:]]|[[:space:]]$')", name="ck_predictions_reasoning"),
    )
    op.add_column("bets", sa.Column("prediction_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_bets_prediction", "bets", "predictions", ["prediction_id"], ["id"], ondelete="RESTRICT")
    op.create_unique_constraint("uq_bets_prediction", "bets", ["prediction_id"])
    op.drop_constraint("ck_run_games_state", "run_games", type_="check")
    op.create_check_constraint("ck_run_games_state", "run_games",
        "state IN ('queued', 'analysing', 'retrying', 'predicted', 'bet_created', 'abstained', 'skipped')")
    op.execute("""
        CREATE FUNCTION protect_prediction() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Final forecast inputs are immutable';
        END $$;
        CREATE TRIGGER predictions_immutable BEFORE UPDATE OR DELETE ON predictions
        FOR EACH ROW EXECUTE FUNCTION protect_prediction();
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM predictions)
            THEN RAISE EXCEPTION 'Cannot downgrade with retained forecasts'; END IF;
        END $$;
    """)
    op.drop_constraint("ck_run_games_state", "run_games", type_="check")
    op.create_check_constraint("ck_run_games_state", "run_games",
        "state IN ('queued', 'analysing', 'retrying', 'predicted', 'bet_created', 'skipped')")
    op.drop_column("bets", "prediction_id")
    op.drop_table("predictions")
    op.execute("DROP FUNCTION protect_prediction()")
