"""Scope ingress identities by league without replacing historical data."""
from alembic import op
import sqlalchemy as sa

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade():
    for table, constraint in (
        ("games", "ck_games_league"),
        ("provider_game_links", "ck_provider_game_links_league"),
        ("refresh_runs", "ck_refresh_runs_league"),
    ):
        op.add_column(table, sa.Column("league", sa.String(16), nullable=False, server_default="ncaaf"))
        op.create_check_constraint(constraint, table, "league IN ('ncaaf', 'ncaab')")
    op.alter_column("games", "week", existing_type=sa.Integer(), nullable=True)
    op.create_index("ix_games_league_start_time", "games", ["league", "start_time"])
    op.create_unique_constraint("uq_games_id_league", "games", ["id", "league"])
    # The original migration left this FK unnamed; discover its database name.
    for fk in sa.inspect(op.get_bind()).get_foreign_keys("provider_game_links"):
        if fk["constrained_columns"] == ["game_id"]:
            op.drop_constraint(fk["name"], "provider_game_links", type_="foreignkey")
    op.create_foreign_key("fk_provider_game_links_game_league", "provider_game_links", "games",
                          ["game_id", "league"], ["id", "league"], ondelete="RESTRICT")
    op.drop_constraint("uq_provider_game_identity", "provider_game_links", type_="unique")
    op.create_unique_constraint("uq_provider_game_identity", "provider_game_links", ["provider", "league", "external_id"])
    op.drop_constraint("ck_provider_call_cost", "provider_call_reservations", type_="check")
    op.create_check_constraint("ck_provider_call_cost", "provider_call_reservations",
                               "estimated_cost >= 0 AND (actual_cost IS NULL OR actual_cost >= 0)")


def downgrade():
    # Check everything before DDL. Never delete history or manufacture week/cost values.
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM games WHERE league = 'ncaab')
           OR EXISTS (SELECT 1 FROM provider_game_links WHERE league = 'ncaab')
           OR EXISTS (SELECT 1 FROM refresh_runs WHERE league = 'ncaab') THEN
            RAISE EXCEPTION 'Cannot downgrade: retained basketball data';
        END IF;
        IF EXISTS (SELECT 1 FROM games WHERE week IS NULL)
           OR EXISTS (SELECT 1 FROM provider_call_reservations WHERE estimated_cost = 0) THEN
            RAISE EXCEPTION 'Cannot downgrade: null weeks or zero-cost reservations are not representable';
        END IF;
    END $$;""")
    op.drop_constraint("ck_provider_call_cost", "provider_call_reservations", type_="check")
    op.create_check_constraint("ck_provider_call_cost", "provider_call_reservations",
                               "estimated_cost > 0 AND (actual_cost IS NULL OR actual_cost >= 0)")
    op.drop_constraint("fk_provider_game_links_game_league", "provider_game_links", type_="foreignkey")
    op.create_foreign_key("provider_game_links_game_id_fkey", "provider_game_links", "games",
                          ["game_id"], ["id"], ondelete="RESTRICT")
    op.drop_constraint("uq_provider_game_identity", "provider_game_links", type_="unique")
    op.create_unique_constraint("uq_provider_game_identity", "provider_game_links", ["provider", "external_id"])
    op.drop_constraint("uq_games_id_league", "games", type_="unique")
    op.drop_index("ix_games_league_start_time", table_name="games")
    op.alter_column("games", "week", existing_type=sa.Integer(), nullable=False)
    for table, constraint in (
        ("refresh_runs", "ck_refresh_runs_league"),
        ("provider_game_links", "ck_provider_game_links_league"),
        ("games", "ck_games_league"),
    ):
        op.drop_constraint(constraint, table, type_="check")
        op.drop_column(table, "league")
