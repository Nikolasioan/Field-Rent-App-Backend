"""Push notifications: devices, per-person settings, the notification inbox (also the delivery
queue), league and team follows, and an index for the reminder scans.

Revision ID: e5f8a3c2d901
Revises: d7e2b5a91c40
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e5f8a3c2d901"
down_revision: str | Sequence[str] | None = "d7e2b5a91c40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "notification_settings",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("disabled_categories", postgresql.ARRAY(sa.String(length=24)), server_default="{}", nullable=False),
        sa.Column("quiet_hours_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("quiet_start", sa.Time(), server_default="23:00", nullable=False),
        sa.Column("quiet_end", sa.Time(), server_default="08:00", nullable=False),
        sa.Column("timezone", sa.String(length=64), server_default="Europe/Athens", nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_notification_settings_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_notification_settings")),
    )
    op.create_table(
        "notifications",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("type", sa.String(length=40), nullable=False),
        sa.Column("category", sa.String(length=24), nullable=False),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("ref", sa.String(length=80), nullable=True),
        sa.Column("dedup_key", sa.String(length=120), nullable=True),
        sa.Column("batch_key", sa.String(length=120), nullable=True),
        sa.Column(
            "status",
            sa.Enum("pending", "sending", "sent", "stored", "expired", "cancelled", name="notification_status"),
            nullable=False,
        ),
        sa.Column("deliver_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.SmallInteger(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("body", sa.String(length=600), nullable=True),
        sa.Column("link", sa.String(length=200), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pushed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_notifications_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notifications")),
        sa.UniqueConstraint("user_id", "dedup_key", name="uq_notifications_user_dedup"),
    )
    op.create_index(
        "ix_notifications_due",
        "notifications",
        ["deliver_after"],
        unique=False,
        postgresql_where=sa.text("status IN ('pending', 'sending')"),
    )
    op.create_index(
        "ix_notifications_ref", "notifications", ["ref"], unique=False, postgresql_where=sa.text("status = 'pending'")
    )
    op.create_index("ix_notifications_user_delivered", "notifications", ["user_id", "delivered_at"], unique=False)
    op.create_index(
        "uq_notifications_open_batch",
        "notifications",
        ["user_id", "batch_key"],
        unique=True,
        postgresql_where=sa.text("status = 'pending' AND batch_key IS NOT NULL"),
    )
    op.create_table(
        "push_devices",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("token", sa.String(length=512), nullable=False),
        sa.Column("session_id", sa.UUID(), nullable=True),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("app_version", sa.String(length=32), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_push_devices_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_push_devices")),
        sa.UniqueConstraint("token", name=op.f("uq_push_devices_token")),
    )
    op.create_index(op.f("ix_push_devices_session_id"), "push_devices", ["session_id"], unique=False)
    op.create_index(op.f("ix_push_devices_user_id"), "push_devices", ["user_id"], unique=False)
    op.create_table(
        "league_follows",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("league_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["league_id"], ["leagues.id"], name=op.f("fk_league_follows_league_id_leagues"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_league_follows_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "league_id", name=op.f("pk_league_follows")),
    )
    op.create_index(op.f("ix_league_follows_league_id"), "league_follows", ["league_id"], unique=False)
    op.create_table(
        "league_team_follows",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("team_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["league_teams.id"],
            name=op.f("fk_league_team_follows_team_id_league_teams"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_league_team_follows_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "team_id", name=op.f("pk_league_team_follows")),
    )
    op.create_index(op.f("ix_league_team_follows_team_id"), "league_team_follows", ["team_id"], unique=False)
    op.create_index("ix_bookings_status_start", "bookings", ["status", "start_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_bookings_status_start", table_name="bookings")
    op.drop_index(op.f("ix_league_team_follows_team_id"), table_name="league_team_follows")
    op.drop_table("league_team_follows")
    op.drop_index(op.f("ix_league_follows_league_id"), table_name="league_follows")
    op.drop_table("league_follows")
    op.drop_index(op.f("ix_push_devices_user_id"), table_name="push_devices")
    op.drop_index(op.f("ix_push_devices_session_id"), table_name="push_devices")
    op.drop_table("push_devices")
    op.drop_index(
        "uq_notifications_open_batch",
        table_name="notifications",
        postgresql_where=sa.text("status = 'pending' AND batch_key IS NOT NULL"),
    )
    op.drop_index("ix_notifications_user_delivered", table_name="notifications")
    op.drop_index("ix_notifications_ref", table_name="notifications", postgresql_where=sa.text("status = 'pending'"))
    op.drop_index(
        "ix_notifications_due", table_name="notifications", postgresql_where=sa.text("status IN ('pending', 'sending')")
    )
    op.drop_table("notifications")
    op.drop_table("notification_settings")
    sa.Enum(name="notification_status").drop(op.get_bind(), checkfirst=True)
