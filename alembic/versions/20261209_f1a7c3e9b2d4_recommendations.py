"""Personalised recommendations and "near me": the personalisation setting, venue page views, and an
index on venue coordinates for radius searches.

Revision ID: f1a7c3e9b2d4
Revises: e5f8a3c2d901
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f1a7c3e9b2d4"
down_revision: str | Sequence[str] | None = "e5f8a3c2d901"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("personalization_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.create_table(
        "venue_views",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("company_id", sa.UUID(), nullable=False),
        sa.Column("view_count", sa.Integer(), nullable=False),
        sa.Column("last_viewed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_venue_views_company_id_companies"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_venue_views_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "company_id", name=op.f("pk_venue_views")),
    )
    op.create_index(op.f("ix_venue_views_last_viewed_at"), "venue_views", ["last_viewed_at"], unique=False)
    op.create_index("ix_companies_coordinates", "companies", ["latitude", "longitude"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_companies_coordinates", table_name="companies")
    op.drop_index(op.f("ix_venue_views_last_viewed_at"), table_name="venue_views")
    op.drop_table("venue_views")
    op.drop_column("users", "personalization_enabled")
