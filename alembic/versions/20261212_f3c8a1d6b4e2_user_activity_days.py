"""User activity days: active users, returning users and retention in the admin console.

Revision ID: f3c8a1d6b4e2
Revises: e9a4c7b2d5f8
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f3c8a1d6b4e2"
down_revision: str | None = "e9a4c7b2d5f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("last_active_on", sa.Date(), nullable=True))
    op.create_table(
        "user_activity_days",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "day"),
    )
    op.create_index(op.f("ix_user_activity_days_day"), "user_activity_days", ["day"], unique=False)

    # Start from what we already know: the day each account was created, its last sign-in, and every
    # session refresh still on record (the app refreshes its session whenever it's opened).
    op.execute(
        """
        INSERT INTO user_activity_days (user_id, day)
        SELECT id, (created_at AT TIME ZONE 'Europe/Athens')::date FROM users
        UNION
        SELECT id, (last_login_at AT TIME ZONE 'Europe/Athens')::date FROM users WHERE last_login_at IS NOT NULL
        UNION
        SELECT user_id, (created_at AT TIME ZONE 'Europe/Athens')::date FROM refresh_tokens
        ON CONFLICT DO NOTHING
        """
    )
    op.execute(
        "UPDATE users SET last_active_on = (SELECT max(day) FROM user_activity_days d WHERE d.user_id = users.id)"
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_user_activity_days_day"), table_name="user_activity_days")
    op.drop_table("user_activity_days")
    op.drop_column("users", "last_active_on")
