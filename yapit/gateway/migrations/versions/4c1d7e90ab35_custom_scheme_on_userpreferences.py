"""custom scheme on userpreferences

Revision ID: 4c1d7e90ab35
Revises: 8e3f1a6c2b47
Create Date: 2026-12-26

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "4c1d7e90ab35"
down_revision: str | None = "8e3f1a6c2b47"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "userpreferences",
        sa.Column("custom_scheme", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("userpreferences", "custom_scheme")
