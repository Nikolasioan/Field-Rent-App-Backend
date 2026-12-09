"""Notification inbox "seen" marker: the bell badge counts only what arrived since the inbox was
last opened.

Revision ID: a3d9e6b1c4f7
Revises: f1a7c3e9b2d4
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a3d9e6b1c4f7"
down_revision: str | Sequence[str] | None = "f1a7c3e9b2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("notification_settings", sa.Column("inbox_seen_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("notification_settings", "inbox_seen_at")
