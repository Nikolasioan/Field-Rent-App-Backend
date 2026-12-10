"""Joining and running leagues together: members with roles (main coordinator, coordinator, member),
invitations by email and invite codes, join requests with a team for public leagues, and the member
who manages a team. Every league's creator becomes its main coordinator, and a league no longer
disappears when its creator's account does.

Revision ID: a3c9e7f1b2d6
Revises: f1a7c3e9b2d4
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

league_role = postgresql.ENUM("main", "coordinator", "member", name="league_role", create_type=False)

# revision identifiers, used by Alembic.
revision: str = "a3c9e7f1b2d6"
down_revision: str | Sequence[str] | None = "f1a7c3e9b2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    league_role.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "league_invites",
        sa.Column("league_id", sa.UUID(), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("role", league_role, server_default="member", nullable=False),
        sa.Column("invited_by_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["invited_by_id"], ["users.id"], name=op.f("fk_league_invites_invited_by_id_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["league_id"], ["leagues.id"], name=op.f("fk_league_invites_league_id_leagues"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_league_invites")),
        sa.UniqueConstraint("league_id", "email", name="uq_league_invites_league_email"),
    )
    op.create_index(op.f("ix_league_invites_email"), "league_invites", ["email"], unique=False)
    op.create_table(
        "league_members",
        sa.Column("league_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("role", league_role, server_default="member", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("role_since", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["league_id"], ["leagues.id"], name=op.f("fk_league_members_league_id_leagues"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_league_members_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("league_id", "user_id", name=op.f("pk_league_members")),
    )
    # Whoever created a league so far organizes it: they become its main coordinator.
    op.execute(
        "INSERT INTO league_members (league_id, user_id, role, created_at, role_since) "
        "SELECT id, organizer_id, 'main', created_at, created_at FROM leagues WHERE organizer_id IS NOT NULL"
    )
    op.create_index(op.f("ix_league_members_user_id"), "league_members", ["user_id"], unique=False)
    op.create_table(
        "league_join_requests",
        sa.Column("league_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.Enum("pending", "approved", "declined", name="join_request_status"), nullable=False),
        sa.Column("team_name", sa.String(length=60), nullable=False),
        sa.Column("short_name", sa.String(length=4), nullable=True),
        sa.Column("color", sa.String(length=7), nullable=True),
        sa.Column("contact_phone", sa.String(length=32), nullable=True),
        sa.Column("message", sa.String(length=300), nullable=True),
        sa.Column("players", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("decline_reason", sa.String(length=200), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("team_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["league_id"], ["leagues.id"], name=op.f("fk_league_join_requests_league_id_leagues"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["league_teams.id"],
            name=op.f("fk_league_join_requests_team_id_league_teams"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_league_join_requests_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_league_join_requests")),
    )
    op.create_index(
        "ix_league_join_requests_league_status", "league_join_requests", ["league_id", "status"], unique=False
    )
    op.create_index(
        "uq_league_join_requests_pending",
        "league_join_requests",
        ["league_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.add_column("league_teams", sa.Column("manager_id", sa.UUID(), nullable=True))
    op.create_index(op.f("ix_league_teams_manager_id"), "league_teams", ["manager_id"], unique=False)
    op.create_foreign_key(
        op.f("fk_league_teams_manager_id_users"), "league_teams", "users", ["manager_id"], ["id"], ondelete="SET NULL"
    )
    op.add_column("leagues", sa.Column("accepts_requests", sa.Boolean(), server_default="false", nullable=False))
    op.add_column("leagues", sa.Column("invite_code", sa.String(length=8), nullable=True))
    op.alter_column("leagues", "organizer_id", existing_type=sa.UUID(), nullable=True)
    op.create_unique_constraint(op.f("uq_leagues_invite_code"), "leagues", ["invite_code"])
    op.drop_constraint(op.f("fk_leagues_organizer_id_users"), "leagues", type_="foreignkey")
    op.create_foreign_key(
        op.f("fk_leagues_organizer_id_users"), "leagues", "users", ["organizer_id"], ["id"], ondelete="SET NULL"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("fk_leagues_organizer_id_users"), "leagues", type_="foreignkey")
    op.create_foreign_key(
        op.f("fk_leagues_organizer_id_users"), "leagues", "users", ["organizer_id"], ["id"], ondelete="CASCADE"
    )
    op.drop_constraint(op.f("uq_leagues_invite_code"), "leagues", type_="unique")
    op.execute(
        "UPDATE leagues SET organizer_id = (SELECT m.user_id FROM league_members m WHERE m.league_id = leagues.id "
        "AND m.role = 'main' ORDER BY m.role_since LIMIT 1) WHERE organizer_id IS NULL"
    )
    op.execute("DELETE FROM leagues WHERE organizer_id IS NULL")  # nobody left to own it
    op.alter_column("leagues", "organizer_id", existing_type=sa.UUID(), nullable=False)
    op.drop_column("leagues", "invite_code")
    op.drop_column("leagues", "accepts_requests")
    op.drop_constraint(op.f("fk_league_teams_manager_id_users"), "league_teams", type_="foreignkey")
    op.drop_index(op.f("ix_league_teams_manager_id"), table_name="league_teams")
    op.drop_column("league_teams", "manager_id")
    op.drop_index(
        "uq_league_join_requests_pending",
        table_name="league_join_requests",
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.drop_index("ix_league_join_requests_league_status", table_name="league_join_requests")
    op.drop_table("league_join_requests")
    op.drop_index(op.f("ix_league_members_user_id"), table_name="league_members")
    op.drop_table("league_members")
    op.drop_index(op.f("ix_league_invites_email"), table_name="league_invites")
    op.drop_table("league_invites")
    sa.Enum(name="join_request_status").drop(op.get_bind(), checkfirst=True)
    league_role.drop(op.get_bind(), checkfirst=True)
