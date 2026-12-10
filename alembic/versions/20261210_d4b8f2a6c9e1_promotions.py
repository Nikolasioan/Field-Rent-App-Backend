"""Promotions: automatic deals and discount codes, and the discount on each booking.

Revision ID: d4b8f2a6c9e1
Revises: c8f4a2e6d1b9
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d4b8f2a6c9e1"
down_revision: str | Sequence[str] | None = "c8f4a2e6d1b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

promotion_kind = postgresql.ENUM("deal", "code", name="promotion_kind", create_type=False)
discount_type = postgresql.ENUM("percent", "amount", name="discount_type", create_type=False)


def upgrade() -> None:
    promotion_kind.create(op.get_bind(), checkfirst=True)
    discount_type.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "promotions",
        sa.Column("company_id", sa.UUID(), nullable=False),
        sa.Column("kind", promotion_kind, nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("code", sa.String(length=20), nullable=True),
        sa.Column("discount_type", discount_type, nullable=False),
        sa.Column("discount_value", sa.Integer(), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=True),
        sa.Column("weekdays", postgresql.ARRAY(sa.SmallInteger()), nullable=True),
        sa.Column("start_time", sa.Time(), nullable=True),
        sa.Column("end_time", sa.Time(), nullable=True),
        sa.Column("field_ids", postgresql.ARRAY(sa.UUID()), nullable=True),
        sa.Column("max_uses", sa.Integer(), nullable=True),
        sa.Column("once_per_player", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("new_customers_only", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("min_minutes", sa.SmallInteger(), nullable=True),
        sa.Column("is_paused", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("announced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("(kind = 'code') = (code IS NOT NULL)", name=op.f("ck_promotions_code_matches_kind")),
        sa.CheckConstraint("discount_value > 0", name=op.f("ck_promotions_discount_positive")),
        sa.CheckConstraint(
            "discount_type <> 'percent' OR discount_value <= 100", name=op.f("ck_promotions_percent_at_most_100")
        ),
        sa.CheckConstraint("ends_on IS NULL OR ends_on >= starts_on", name=op.f("ck_promotions_ends_after_start")),
        sa.CheckConstraint(
            "(start_time IS NULL) = (end_time IS NULL)", name=op.f("ck_promotions_time_window_complete")
        ),
        sa.CheckConstraint("max_uses IS NULL OR max_uses > 0", name=op.f("ck_promotions_max_uses_positive")),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_promotions_company_id_companies"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_promotions")),
    )
    op.create_index("ix_promotions_company", "promotions", ["company_id", "starts_on"])
    op.create_index(
        "uq_promotions_live_code",
        "promotions",
        ["company_id", "code"],
        unique=True,
        postgresql_where=sa.text("code IS NOT NULL AND ended_at IS NULL"),
    )

    op.add_column("bookings", sa.Column("promotion_id", sa.UUID(), nullable=True))
    op.add_column("bookings", sa.Column("discount_cents", sa.Integer(), server_default="0", nullable=False))
    op.create_foreign_key(
        op.f("fk_bookings_promotion_id_promotions"),
        "bookings",
        "promotions",
        ["promotion_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(op.f("ck_bookings_discount_non_negative"), "bookings", "discount_cents >= 0")
    op.create_check_constraint(
        op.f("ck_bookings_discount_has_promotion"), "bookings", "promotion_id IS NOT NULL OR discount_cents = 0"
    )
    op.create_index(
        "ix_bookings_promotion", "bookings", ["promotion_id"], postgresql_where=sa.text("promotion_id IS NOT NULL")
    )


def downgrade() -> None:
    op.drop_index("ix_bookings_promotion", table_name="bookings")
    op.drop_constraint(op.f("ck_bookings_discount_has_promotion"), "bookings", type_="check")
    op.drop_constraint(op.f("ck_bookings_discount_non_negative"), "bookings", type_="check")
    op.drop_constraint(op.f("fk_bookings_promotion_id_promotions"), "bookings", type_="foreignkey")
    op.drop_column("bookings", "discount_cents")
    op.drop_column("bookings", "promotion_id")
    op.drop_index("uq_promotions_live_code", table_name="promotions")
    op.drop_index("ix_promotions_company", table_name="promotions")
    op.drop_table("promotions")
    discount_type.drop(op.get_bind(), checkfirst=True)
    promotion_kind.drop(op.get_bind(), checkfirst=True)
