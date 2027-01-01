"""Use hash or merge joins for the season crosswalk and schedule comparisons."""
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER VIEW basketball_fixture_pairs RENAME TO basketball_fixture_candidates")
    op.execute("""
        CREATE FUNCTION read_basketball_fixture_pairs()
        RETURNS SETOF basketball_fixture_candidates
        LANGUAGE sql STABLE SET enable_nestloop = off SET jit = off
        AS 'SELECT * FROM basketball_fixture_candidates'
    """)
    op.execute("CREATE VIEW basketball_fixture_pairs AS SELECT * FROM read_basketball_fixture_pairs()")


def downgrade():
    op.execute("DROP VIEW basketball_fixture_pairs")
    op.execute("DROP FUNCTION read_basketball_fixture_pairs()")
    op.execute("ALTER VIEW basketball_fixture_candidates RENAME TO basketball_fixture_pairs")
