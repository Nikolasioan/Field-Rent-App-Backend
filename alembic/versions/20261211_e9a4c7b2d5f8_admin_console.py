"""Admin console: admin accounts, sessions, sign-in challenges, the append-only audit log, and
suspension / checking of users and venues.

Revision ID: e9a4c7b2d5f8
Revises: d4b8f2a6c9e1
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.modules.admin.models import AUDIT_LOG_IMMUTABLE_FUNCTION, AUDIT_LOG_IMMUTABLE_TRIGGER

# revision identifiers, used by Alembic.
revision: str = "e9a4c7b2d5f8"
down_revision: str | Sequence[str] | None = "d4b8f2a6c9e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "admin_accounts",
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("full_name", sa.String(length=100), nullable=False),
        sa.Column("role", sa.Enum("super_admin", "support", "viewer", name="admin_role"), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=True),
        sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("totp_secret", sa.String(length=255), nullable=True),
        sa.Column("totp_last_step", sa.BigInteger(), nullable=True),
        sa.Column("totp_pending_secret", sa.String(length=255), nullable=True),
        sa.Column("recovery_codes", postgresql.ARRAY(sa.String(length=64)), server_default="{}", nullable=False),
        sa.Column("setup_token_hash", sa.String(length=64), nullable=True),
        sa.Column("setup_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_login_ip", sa.String(length=64), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["admin_accounts.id"],
            name=op.f("fk_admin_accounts_created_by_id_admin_accounts"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_accounts")),
        sa.UniqueConstraint("email", name=op.f("uq_admin_accounts_email")),
        sa.UniqueConstraint("setup_token_hash", name=op.f("uq_admin_accounts_setup_token_hash")),
    )
    op.create_table(
        "admin_audit_log",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("admin_id", sa.UUID(), nullable=True),
        sa.Column("admin_email", sa.String(length=254), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=True),
        sa.Column("target_id", sa.String(length=64), nullable=True),
        sa.Column("target_label", sa.String(length=200), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("ip", sa.String(length=64), nullable=True),
        sa.Column("user_agent", sa.String(length=300), nullable=True),
        sa.Column("request_id", sa.String(length=32), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_audit_log")),
    )
    op.create_index("ix_admin_audit_log_action", "admin_audit_log", ["action", "created_at"], unique=False)
    op.create_index("ix_admin_audit_log_admin", "admin_audit_log", ["admin_id", "created_at"], unique=False)
    op.create_index("ix_admin_audit_log_created", "admin_audit_log", ["created_at"], unique=False)
    op.create_index(
        "ix_admin_audit_log_target", "admin_audit_log", ["target_type", "target_id", "created_at"], unique=False
    )
    op.create_table(
        "admin_login_challenges",
        sa.Column("admin_id", sa.UUID(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ip", sa.String(length=64), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["admin_id"],
            ["admin_accounts.id"],
            name=op.f("fk_admin_login_challenges_admin_id_admin_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_login_challenges")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_admin_login_challenges_token_hash")),
    )
    op.create_index(op.f("ix_admin_login_challenges_admin_id"), "admin_login_challenges", ["admin_id"], unique=False)
    op.create_table(
        "admin_sessions",
        sa.Column("admin_id", sa.UUID(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("elevated_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ip", sa.String(length=64), nullable=True),
        sa.Column("user_agent", sa.String(length=300), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["admin_id"],
            ["admin_accounts.id"],
            name=op.f("fk_admin_sessions_admin_id_admin_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_sessions")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_admin_sessions_token_hash")),
    )
    op.create_index("ix_admin_sessions_admin", "admin_sessions", ["admin_id", "created_at"], unique=False)
    op.add_column("companies", sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("companies", sa.Column("suspension_reason", sa.String(length=500), nullable=True))
    op.add_column("companies", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("companies", sa.Column("reviewed_by_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        op.f("fk_companies_reviewed_by_id_admin_accounts"),
        "companies",
        "admin_accounts",
        ["reviewed_by_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("users", sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("suspension_reason", sa.String(length=500), nullable=True))
    # The audit log can only grow: the database itself refuses updates and deletes.
    op.execute(AUDIT_LOG_IMMUTABLE_FUNCTION)
    op.execute(AUDIT_LOG_IMMUTABLE_TRIGGER)
    # The app's old "admin" role granted owner rights over every venue from the phone app. Platform
    # administration now happens only in the admin console; such accounts keep their own venues.
    op.execute("UPDATE users SET role = 'owner' WHERE role = 'admin'")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS admin_audit_log_immutable ON admin_audit_log")
    op.execute("DROP FUNCTION IF EXISTS admin_audit_log_immutable()")
    op.drop_column("users", "suspension_reason")
    op.drop_column("users", "suspended_at")
    op.drop_constraint(op.f("fk_companies_reviewed_by_id_admin_accounts"), "companies", type_="foreignkey")
    op.drop_column("companies", "reviewed_by_id")
    op.drop_column("companies", "reviewed_at")
    op.drop_column("companies", "suspension_reason")
    op.drop_column("companies", "suspended_at")
    op.drop_index("ix_admin_sessions_admin", table_name="admin_sessions")
    op.drop_table("admin_sessions")
    op.drop_index(op.f("ix_admin_login_challenges_admin_id"), table_name="admin_login_challenges")
    op.drop_table("admin_login_challenges")
    op.drop_index("ix_admin_audit_log_target", table_name="admin_audit_log")
    op.drop_index("ix_admin_audit_log_created", table_name="admin_audit_log")
    op.drop_index("ix_admin_audit_log_admin", table_name="admin_audit_log")
    op.drop_index("ix_admin_audit_log_action", table_name="admin_audit_log")
    op.drop_table("admin_audit_log")
    op.drop_table("admin_accounts")
    sa.Enum(name="admin_role").drop(op.get_bind(), checkfirst=True)
