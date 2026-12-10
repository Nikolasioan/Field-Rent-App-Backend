"""Booking source (app, phone, walk-in), weekly series and no-shows.

Revision ID: c8f4a2e6d1b9
Revises: b7e2d4a9c1f3
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c8f4a2e6d1b9"
down_revision: str | Sequence[str] | None = "b7e2d4a9c1f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

booking_source = postgresql.ENUM("app", "phone", "walk_in", name="booking_source", create_type=False)


def upgrade() -> None:
    booking_source.create(op.get_bind(), checkfirst=True)
    op.add_column("bookings", sa.Column("source", booking_source, server_default="app", nullable=False))
    op.add_column("bookings", sa.Column("series_id", sa.UUID(), nullable=True))
    op.add_column("bookings", sa.Column("no_show", sa.Boolean(), server_default=sa.text("false"), nullable=False))
    # Bookings the venue typed in before this change were mostly phone calls.
    op.execute("UPDATE bookings SET source = 'phone' WHERE user_id IS NULL AND created_by_id IS NOT NULL")
    op.create_check_constraint(
        op.f("ck_bookings_manual_has_no_player"), "bookings", "source = 'app' OR user_id IS NULL"
    )
    op.create_index(
        "ix_bookings_series",
        "bookings",
        ["series_id", "start_at"],
        postgresql_where=sa.text("series_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_bookings_series", table_name="bookings")
    op.drop_constraint(op.f("ck_bookings_manual_has_no_player"), "bookings", type_="check")
    op.drop_column("bookings", "no_show")
    op.drop_column("bookings", "series_id")
    op.drop_column("bookings", "source")
    booking_source.drop(op.get_bind(), checkfirst=True)
