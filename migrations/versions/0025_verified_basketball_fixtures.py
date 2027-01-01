"""Group independently stored ESPN and CBBD finals by verified fixture."""
from alembic import op
from sqlalchemy import text

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE VIEW basketball_fixture_pairs AS
        WITH aliases AS (
            SELECT season, lower(trim(label)) AS label, min(team_id::text)::uuid AS team_id
            FROM historical_records
            CROSS JOIN LATERAL (VALUES (payload->>'espn_location'), (payload->>'espn_display_name'),
                (payload->>'espn_pbp_name'), (payload->>'fox_team_name')) names(label)
            WHERE league='ncaab' AND dataset='team_crosswalk' AND provider='hoopr'
                AND team_id IS NOT NULL AND trim(label) <> ''
            GROUP BY season, lower(trim(label)) HAVING count(DISTINCT team_id)=1
        ), fixtures AS (
            SELECT DISTINCT g.id, g.season, g.start_time, g.home_score, g.away_score,
                h.team_id AS home_id, a.team_id AS away_id, l.provider
            FROM games g JOIN provider_game_links l ON l.game_id=g.id
            JOIN aliases h ON h.season=g.season AND h.label=lower(trim(g.home_team))
            JOIN aliases a ON a.season=g.season AND a.label=lower(trim(g.away_team))
            WHERE g.league='ncaab' AND g.status='completed' AND g.start_time IS NOT NULL
                AND h.team_id<>a.team_id AND l.provider IN ('espn','cbbd')
                AND (l.provider<>'espn' OR (g.home_team_id=h.team_id AND g.away_team_id=a.team_id))
        ), candidates AS (
            SELECT e.id AS canonical_id, c.id AS source_id,
                (e.home_score=c.home_score AND e.away_score=c.away_score) AS scores_agree,
                count(*) OVER (PARTITION BY e.id) AS espn_matches,
                count(*) OVER (PARTITION BY c.id) AS cbbd_matches
            FROM fixtures e JOIN fixtures c USING (season,start_time,home_id,away_id)
            WHERE e.provider='espn' AND c.provider='cbbd' AND e.id<>c.id
        )
        SELECT canonical_id, source_id,
            CASE WHEN espn_matches<>1 OR cbbd_matches<>1 THEN 'ambiguous'
                 WHEN scores_agree THEN 'verified' ELSE 'conflicting_score' END AS status
        FROM candidates
    """)
    op.create_index("ix_historical_team_crosswalk_season", "historical_records", ["season"],
                    postgresql_where=text("dataset='team_crosswalk' AND provider='hoopr'"))


def downgrade():
    op.drop_index("ix_historical_team_crosswalk_season", table_name="historical_records")
    op.execute("DROP VIEW basketball_fixture_pairs")
