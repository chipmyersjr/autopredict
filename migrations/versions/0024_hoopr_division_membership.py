"""Fill missing division from the saved hoopR season conference crosswalk."""

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        UPDATE team_seasons AS membership
        SET division = 'D-I', updated_at = now()
        FROM historical_records AS source
        WHERE source.league = 'ncaab'
          AND source.provider = 'hoopr'
          AND source.dataset = 'team_crosswalk'
          AND jsonb_typeof(source.payload -> 'espn_conference') = 'string'
          AND length(btrim(source.payload ->> 'espn_conference')) BETWEEN 1 AND 255
          AND coalesce(btrim(source.payload ->> 'division'), '') = ''
          AND membership.league = source.league
          AND membership.team_id = source.team_id
          AND membership.season = source.season
          AND membership.division IS NULL
    """)


def downgrade():
    # Keep verified membership data, which the earlier schema already supports.
    pass
