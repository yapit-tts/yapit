"""allowance months

A billing period longer than a month is split into months, each with a usageperiod row of its own.
A subscriber in the middle of such a period starts at the month they are in: in its first month the row they
have becomes that month's, later a new row gives them a full allowance.

Revision ID: 3f9c2e7a5d14
Revises: 8e3f1a6c2b47
Create Date: 2026-12-26

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3f9c2e7a5d14"
down_revision: str | None = "8e3f1a6c2b47"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The server default stays: the previous gateway goes on inserting rows until the new one has started.
    op.add_column(
        "usageperiod", sa.Column("carried_by_renewal", sa.Boolean(), nullable=False, server_default=sa.false())
    )

    # Stripe's periods here are a month (at most 31 days) or a year; months count in UTC whatever the session's zone.
    op.execute("""
        INSERT INTO usageperiod (
            user_id, plan_id, period_start, period_end,
            server_kokoro_characters, premium_voice_characters, ocr_tokens
        )
        SELECT DISTINCT ON (s.user_id)
            s.user_id,
            s.plan_id,
            (s.current_period_start AT TIME ZONE 'UTC' + make_interval(months => k)) AT TIME ZONE 'UTC',
            CASE k
                WHEN 11 THEN s.current_period_end
                ELSE (s.current_period_start AT TIME ZONE 'UTC' + make_interval(months => k + 1)) AT TIME ZONE 'UTC'
            END,
            0, 0, 0
        FROM usersubscription s, generate_series(0, 11) k
        WHERE s.status IN ('active', 'trialing', 'past_due')
          AND s.current_period_end > s.current_period_start + interval '60 days'
          AND (k = 0 OR (s.current_period_start AT TIME ZONE 'UTC' + make_interval(months => k)) <= now() AT TIME ZONE 'UTC')
        ORDER BY s.user_id, k DESC
        ON CONFLICT (user_id, period_start) DO UPDATE SET period_end = excluded.period_end
    """)


def downgrade() -> None:
    op.drop_column("usageperiod", "carried_by_renewal")
