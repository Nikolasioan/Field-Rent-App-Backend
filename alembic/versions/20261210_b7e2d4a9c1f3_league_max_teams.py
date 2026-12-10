"""League team limit set by the organizer.

Revision ID: b7e2d4a9c1f3
Revises: a3d9e6b1c4f7
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7e2d4a9c1f3"
down_revision: str | Sequence[str] | None = "a3d9e6b1c4f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("leagues", sa.Column("max_teams", sa.SmallInteger(), nullable=True))
    op.create_check_constraint(
        op.f("ck_leagues_max_teams_range"), "leagues", "max_teams IS NULL OR max_teams BETWEEN 2 AND 32"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_leagues_max_teams_range"), "leagues", type_="check")
    op.drop_column("leagues", "max_teams")
