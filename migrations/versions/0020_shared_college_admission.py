"""Allow historical sync calls to use the existing provider quota ledger."""

from alembic import op
import sqlalchemy as sa

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        UPDATE provider_quota_periods
        SET resets_at = (date_trunc('month', greatest(starts_at, coalesce(checked_at, created_at)) AT TIME ZONE 'UTC')
                         + interval '1 month') AT TIME ZONE 'UTC'
        WHERE provider = 'cfbd' AND is_current AND resets_at IS NULL
    """)
    op.add_column("provider_call_reservations", sa.Column("historical_run_id", sa.Uuid()))
    op.create_foreign_key("fk_provider_call_historical_run", "provider_call_reservations",
                          "historical_sync_runs", ["historical_run_id"], ["id"], ondelete="RESTRICT")
    op.create_index("ix_provider_call_reservations_historical_run_id",
                    "provider_call_reservations", ["historical_run_id"])
    op.alter_column("provider_call_reservations", "run_id", nullable=True)
    op.create_check_constraint("ck_provider_call_owner", "provider_call_reservations",
                               "num_nonnulls(run_id, historical_run_id) = 1")


def downgrade():
    # Keep the quota counters and refresh history. The old schema has no owner
    # field for historical attempts, which were charged atomically at dispatch.
    op.execute("DELETE FROM provider_call_reservations WHERE historical_run_id IS NOT NULL")
    op.drop_constraint("ck_provider_call_owner", "provider_call_reservations", type_="check")
    op.alter_column("provider_call_reservations", "run_id", nullable=False)
    op.drop_index("ix_provider_call_reservations_historical_run_id", table_name="provider_call_reservations")
    op.drop_constraint("fk_provider_call_historical_run", "provider_call_reservations", type_="foreignkey")
    op.drop_column("provider_call_reservations", "historical_run_id")
