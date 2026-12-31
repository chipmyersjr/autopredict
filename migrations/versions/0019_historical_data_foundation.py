"""Add canonical basketball identities, historical research data and sync state."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('teams',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('league', sa.String(length=16), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("league IN ('ncaaf', 'ncaab')", name='ck_teams_league'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'league', name='uq_teams_id_league')
    )
    op.create_table('players',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('league', sa.String(length=16), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("league IN ('ncaaf', 'ncaab')", name='ck_players_league'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'league', name='uq_players_id_league')
    )
    op.create_table('conferences',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('league', sa.String(length=16), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("league IN ('ncaaf', 'ncaab')", name='ck_conferences_league'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'league', name='uq_conferences_id_league'),
        sa.UniqueConstraint('league', 'name', name='uq_conference_name')
    )
    op.create_table('historical_sync_runs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('league', sa.String(length=16), nullable=False),
        sa.Column('request_id', sa.Uuid(), nullable=False),
        sa.Column('status', sa.String(length=20), server_default='queued', nullable=False),
        sa.Column('generation', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('owner_token', sa.Uuid(), nullable=True),
        sa.Column('lease_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('cancel_requested_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('counts', postgresql.JSONB(), server_default='{}', nullable=False),
        sa.Column('error', postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("(status = 'running' AND generation > 0 AND owner_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR (status <> 'running' AND owner_token IS NULL AND lease_expires_at IS NULL)", name='ck_historical_sync_run_lease'),
        sa.CheckConstraint("league IN ('ncaaf', 'ncaab')", name='ck_historical_sync_runs_league'),
        sa.CheckConstraint("status IN ('queued', 'running', 'complete', 'partial', 'quota_paused', 'failed', 'canceled')", name='ck_historical_sync_run_status'),
        sa.CheckConstraint('generation >= 0', name='ck_historical_sync_run_generation'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('league', 'request_id', name='uq_historical_sync_request')
    )
    op.create_index('ix_historical_sync_active_league', 'historical_sync_runs', ['league'], unique=True, postgresql_where=sa.text("status IN ('queued', 'running')"))

    op.add_column("games", sa.Column("home_team_id", sa.Uuid()))
    op.add_column("games", sa.Column("away_team_id", sa.Uuid()))
    op.add_column("games", sa.Column("neutral_site", sa.Boolean()))
    op.add_column("games", sa.Column("game_date", sa.Date()))
    op.add_column("games", sa.Column("date_precision", sa.String(8), nullable=False, server_default="exact"))
    op.alter_column("games", "start_time", existing_type=sa.DateTime(timezone=True), nullable=True)
    for side in ("home", "away"):
        op.create_foreign_key(f"fk_games_{side}_team_league", "games", "teams",
                              [f"{side}_team_id", "league"], ["id", "league"], ondelete="RESTRICT")
    op.create_check_constraint("ck_games_distinct_teams", "games", "home_team_id <> away_team_id")
    op.create_check_constraint(
        "ck_games_date_precision", "games",
        "(date_precision = 'exact' AND start_time IS NOT NULL) OR "
        "(date_precision = 'day' AND start_time IS NULL AND game_date IS NOT NULL)",
    )
    op.create_index("ix_games_canonical_match", "games", ["league", "season", "home_team_id", "away_team_id"])

    op.add_column("provider_game_links", sa.Column("source_game_date", sa.Date()))
    op.drop_constraint("ck_provider_game_provider", "provider_game_links", type_="check")
    op.create_check_constraint("ck_provider_game_provider", "provider_game_links",
                               "provider IN ('cfbd', 'odds', 'espn', 'cbbd')")

    op.add_column("game_result_changes", sa.Column("historical_sync_run_id", sa.Uuid()))
    op.add_column("game_result_changes", sa.Column("provider_game_link_id", sa.Uuid()))
    op.alter_column("game_result_changes", "run_id", existing_type=sa.Uuid(), nullable=True)
    op.create_foreign_key("fk_result_change_historical_run", "game_result_changes", "historical_sync_runs",
                          ["historical_sync_run_id"], ["id"], ondelete="RESTRICT")
    op.create_index("ix_game_result_changes_historical_sync_run_id", "game_result_changes",
                    ["historical_sync_run_id"])
    op.create_check_constraint("ck_result_change_provenance", "game_result_changes",
                               "num_nonnulls(run_id, historical_sync_run_id) = 1")
    op.create_foreign_key("fk_result_change_provider_game_link", "game_result_changes", "provider_game_links",
                          ["provider_game_link_id"], ["id"], ondelete="RESTRICT")
    op.create_check_constraint("ck_result_change_historical_source", "game_result_changes",
                               "historical_sync_run_id IS NULL OR provider_game_link_id IS NOT NULL")

    op.create_table('historical_sync_partitions',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('league', sa.String(length=16), nullable=False),
        sa.Column('source', sa.String(length=32), nullable=False),
        sa.Column('dataset', sa.String(length=64), nullable=False),
        sa.Column('season', sa.Integer(), nullable=False),
        sa.Column('slice_key', sa.String(length=255), nullable=False),
        sa.Column('status', sa.String(length=20), server_default='pending', nullable=False),
        sa.Column('checkpoint', postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column('asset_hash', sa.String(length=64), nullable=True),
        sa.Column('etag', sa.Text(), nullable=True),
        sa.Column('last_modified', sa.Text(), nullable=True),
        sa.Column('counts', postgresql.JSONB(), server_default='{}', nullable=False),
        sa.Column('gaps', postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column('error', postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column('last_attempt_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_run_id', sa.Uuid(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("league IN ('ncaaf', 'ncaab')", name='ck_historical_sync_partitions_league'),
        sa.CheckConstraint("status IN ('pending', 'running', 'complete', 'partial', 'quota_paused', 'failed', 'canceled')", name='ck_historical_sync_partition_status'),
        sa.ForeignKeyConstraint(['last_run_id'], ['historical_sync_runs.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('league', 'source', 'dataset', 'season', 'slice_key', name='uq_historical_sync_partition')
    )
    op.create_index(op.f('ix_historical_sync_partitions_last_run_id'), 'historical_sync_partitions', ['last_run_id'], unique=False)
    op.create_table('provider_player_links',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('player_id', sa.Uuid(), nullable=False),
        sa.Column('provider', sa.String(length=16), nullable=False),
        sa.Column('league', sa.String(length=16), nullable=False),
        sa.Column('external_id', sa.String(length=255), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint('length(trim(external_id)) > 0', name='ck_provider_player_external_id'),
        sa.ForeignKeyConstraint(['player_id', 'league'], ['players.id', 'players.league'], name='fk_provider_player_league', ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('provider', 'league', 'external_id', name='uq_provider_player_identity')
    )
    op.create_index(op.f('ix_provider_player_links_player_id'), 'provider_player_links', ['player_id'], unique=False)
    op.create_table('provider_team_links',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('team_id', sa.Uuid(), nullable=False),
        sa.Column('provider', sa.String(length=16), nullable=False),
        sa.Column('league', sa.String(length=16), nullable=False),
        sa.Column('external_id', sa.String(length=255), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint('length(trim(external_id)) > 0', name='ck_provider_team_external_id'),
        sa.ForeignKeyConstraint(['team_id', 'league'], ['teams.id', 'teams.league'], name='fk_provider_team_league', ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('provider', 'league', 'external_id', name='uq_provider_team_identity')
    )
    op.create_index(op.f('ix_provider_team_links_team_id'), 'provider_team_links', ['team_id'], unique=False)
    op.create_table('team_seasons',
        sa.Column('team_id', sa.Uuid(), nullable=False),
        sa.Column('season', sa.Integer(), nullable=False),
        sa.Column('league', sa.String(length=16), nullable=False),
        sa.Column('conference_id', sa.Uuid(), nullable=True),
        sa.Column('division', sa.String(length=32), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['conference_id', 'league'], ['conferences.id', 'conferences.league'], name='fk_team_season_conference_league', ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['team_id', 'league'], ['teams.id', 'teams.league'], name='fk_team_season_team_league', ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('team_id', 'season')
    )
    op.create_table('team_snapshots',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('team_id', sa.Uuid(), nullable=False),
        sa.Column('season', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=64), nullable=False),
        sa.Column('source', sa.String(length=32), nullable=False),
        sa.Column('source_period', sa.String(length=128), nullable=False),
        sa.Column('as_of', sa.DateTime(timezone=True), nullable=True),
        sa.Column('payload', postgresql.JSONB(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('team_id', 'season', 'kind', 'source', 'source_period', name='uq_team_snapshot_source_period')
    )
    op.create_table('historical_conflicts',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('league', sa.String(length=16), nullable=False),
        sa.Column('provider', sa.String(length=16), nullable=False),
        sa.Column('external_id', sa.String(length=128), nullable=False),
        sa.Column('game_id', sa.Uuid(), nullable=True),
        sa.Column('sync_run_id', sa.Uuid(), nullable=True),
        sa.Column('refresh_run_id', sa.Uuid(), nullable=True),
        sa.Column('reason', sa.String(length=64), nullable=False),
        sa.Column('evidence', postgresql.JSONB(), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('resolution', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("league IN ('ncaaf', 'ncaab')", name='ck_historical_conflicts_league'),
        sa.ForeignKeyConstraint(['game_id'], ['games.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['refresh_run_id'], ['refresh_runs.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['sync_run_id'], ['historical_sync_runs.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('league', 'provider', 'external_id', 'reason', 'content_hash', name='uq_historical_conflict_evidence')
    )
    op.create_index(op.f('ix_historical_conflicts_game_id'), 'historical_conflicts', ['game_id'], unique=False)
    op.create_index(op.f('ix_historical_conflicts_refresh_run_id'), 'historical_conflicts', ['refresh_run_id'], unique=False)
    op.create_index(op.f('ix_historical_conflicts_sync_run_id'), 'historical_conflicts', ['sync_run_id'], unique=False)
    op.create_table('historical_lines',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('game_id', sa.Uuid(), nullable=False),
        sa.Column('provider', sa.String(length=32), nullable=False),
        sa.Column('book', sa.String(length=128), nullable=False),
        sa.Column('line_kind', sa.String(length=16), nullable=False),
        sa.Column('home_spread', sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column('home_price', sa.Numeric(precision=10, scale=4), nullable=True),
        sa.Column('away_price', sa.Numeric(precision=10, scale=4), nullable=True),
        sa.Column('known_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('payload', postgresql.JSONB(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("line_kind IN ('opening', 'reported', 'closing')", name='ck_historical_line_kind'),
        sa.CheckConstraint('home_price > 1 AND away_price > 1', name='ck_historical_line_prices'),
        sa.ForeignKeyConstraint(['game_id'], ['games.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('game_id', 'provider', 'book', 'line_kind', 'content_hash', name='uq_historical_line_content')
    )
    op.create_table('historical_records',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('league', sa.String(length=16), nullable=False),
        sa.Column('game_id', sa.Uuid(), nullable=True),
        sa.Column('team_id', sa.Uuid(), nullable=True),
        sa.Column('player_id', sa.Uuid(), nullable=True),
        sa.Column('dataset', sa.String(length=64), nullable=False),
        sa.Column('provider', sa.String(length=32), nullable=False),
        sa.Column('source_key', sa.String(length=255), nullable=False),
        sa.Column('season', sa.Integer(), nullable=False),
        sa.Column('as_of', sa.DateTime(timezone=True), nullable=True),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('payload', postgresql.JSONB(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("league IN ('ncaaf', 'ncaab')", name='ck_historical_records_league'),
        sa.ForeignKeyConstraint(['game_id'], ['games.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['player_id'], ['players.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('league', 'dataset', 'provider', 'source_key', name='uq_historical_record_source')
    )
    op.create_index('ix_historical_records_league_season', 'historical_records', ['league', 'season'], unique=False)
    op.create_table('player_game_stats',
        sa.Column('game_id', sa.Uuid(), nullable=False),
        sa.Column('player_id', sa.Uuid(), nullable=False),
        sa.Column('team_id', sa.Uuid(), nullable=False),
        sa.Column('source', sa.String(length=32), nullable=False),
        sa.Column('stats', postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('available_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['game_id'], ['games.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['player_id'], ['players.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('game_id', 'player_id')
    )
    op.create_table('team_game_stats',
        sa.Column('game_id', sa.Uuid(), nullable=False),
        sa.Column('team_id', sa.Uuid(), nullable=False),
        sa.Column('source', sa.String(length=32), nullable=False),
        sa.Column('stats', postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('available_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['game_id'], ['games.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('game_id', 'team_id')
    )



def downgrade():
    # Refuse to lose history or restore NOT NULL with fabricated tipoffs.
    for table in HISTORICAL_TABLES:
        op.execute(f"""DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM {table}) THEN
                RAISE EXCEPTION 'Cannot downgrade: retained historical data in {table}';
            END IF;
        END $$;""")
    op.execute("""DO $$ BEGIN
            IF EXISTS (
                SELECT 1 FROM games
                WHERE home_team_id IS NOT NULL OR away_team_id IS NOT NULL OR neutral_site IS NOT NULL
                   OR game_date IS NOT NULL OR date_precision <> 'exact'
            ) OR EXISTS (
                SELECT 1 FROM provider_game_links
                WHERE provider IN ('espn', 'cbbd') OR source_game_date IS NOT NULL
            ) OR EXISTS (
                SELECT 1 FROM game_result_changes WHERE provider_game_link_id IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'Cannot downgrade: retained canonical identity or date data';
            END IF;
        END $$;""")

    op.drop_constraint("ck_result_change_historical_source", "game_result_changes", type_="check")
    op.drop_constraint("fk_result_change_provider_game_link", "game_result_changes", type_="foreignkey")
    op.drop_column("game_result_changes", "provider_game_link_id")
    op.drop_constraint("ck_result_change_provenance", "game_result_changes", type_="check")
    op.drop_index("ix_game_result_changes_historical_sync_run_id", table_name="game_result_changes")
    op.drop_constraint("fk_result_change_historical_run", "game_result_changes", type_="foreignkey")
    op.alter_column("game_result_changes", "run_id", existing_type=sa.Uuid(), nullable=False)
    op.drop_column("game_result_changes", "historical_sync_run_id")

    op.drop_constraint("ck_provider_game_provider", "provider_game_links", type_="check")
    op.create_check_constraint("ck_provider_game_provider", "provider_game_links", "provider IN ('cfbd', 'odds')")
    op.drop_column("provider_game_links", "source_game_date")

    op.drop_index("ix_games_canonical_match", table_name="games")
    op.drop_constraint("ck_games_date_precision", "games", type_="check")
    op.drop_constraint("ck_games_distinct_teams", "games", type_="check")
    for side in ("home", "away"):
        op.drop_constraint(f"fk_games_{side}_team_league", "games", type_="foreignkey")
    op.alter_column("games", "start_time", existing_type=sa.DateTime(timezone=True), nullable=False)
    for column in ("date_precision", "game_date", "neutral_site", "away_team_id", "home_team_id"):
        op.drop_column("games", column)
    for table in HISTORICAL_TABLES:
        op.drop_table(table)


HISTORICAL_TABLES = (
    "team_game_stats",
    "player_game_stats",
    "historical_records",
    "historical_lines",
    "historical_conflicts",
    "team_snapshots",
    "team_seasons",
    "provider_team_links",
    "provider_player_links",
    "historical_sync_partitions",
    "historical_sync_runs",
    "conferences",
    "players",
    "teams",
)
