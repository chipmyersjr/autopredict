"""Rebucket the active Brave allowance when changing its calendar timezone."""

from collections import Counter
from datetime import date, datetime, time
from uuid import UUID
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

ACCOUNT_ID = UUID("40000000-0000-4000-8000-000000000002")


def rebucket(connection, source_zone, target_zone, now):
    saved = connection.scalar(sa.text(
        "SELECT brave_daily_usage FROM strategies WHERE id = :account FOR UPDATE"
    ), {"account": ACCOUNT_ID})
    if saved is None:
        return

    today = now.astimezone(target_zone).date()
    first = today.replace(day=1)
    target_start = datetime.combine(first, time.min, target_zone)
    source_first = target_start.astimezone(source_zone).date()
    source_last = now.astimezone(source_zone).date()

    # Include full source days when reconciling aggregate counts against traces.
    rows = connection.execute(sa.text("""
        SELECT CAST(timezone(:source, reserved_at) AS date) AS source_day,
               CAST(timezone(:target, reserved_at) AS date) AS target_day,
               count(*) AS reservations
        FROM prediction_searches
        WHERE reserved_at >= :start AND reserved_at <= :now
        GROUP BY 1, 2
    """), {"source": source_zone.key, "target": target_zone.key,
           "start": datetime.combine(source_first, time.min, source_zone), "now": now})
    traced_by_source = Counter()
    active = Counter()
    for source_day, target_day, reservations in rows:
        traced_by_source[source_day] += reservations
        if first <= target_day <= today:
            active[target_day] += reservations

    for day, count in saved.items():
        source_day = date.fromisoformat(day)
        if source_first <= source_day <= source_last:
            untraced = count - traced_by_source[source_day]
            if untraced > 0:
                # A date-only count at the edge could belong to the active
                # month. Charge it there so the cutover cannot release it early.
                active[min(today, max(first, source_day))] += untraced

    connection.execute(sa.text(
        "UPDATE strategies SET brave_daily_usage = :usage WHERE id = :account"
    ).bindparams(sa.bindparam("usage", type_=JSONB)), {
        "account": ACCOUNT_ID, "usage": {day.isoformat(): count for day, count in active.items()},
    })


def upgrade():
    connection = op.get_bind()
    rebucket(connection, ZoneInfo("UTC"), ZoneInfo("America/Los_Angeles"),
             connection.scalar(sa.select(sa.func.clock_timestamp())))


def downgrade():
    connection = op.get_bind()
    rebucket(connection, ZoneInfo("America/Los_Angeles"), ZoneInfo("UTC"),
             connection.scalar(sa.select(sa.func.clock_timestamp())))
