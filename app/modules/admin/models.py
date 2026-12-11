"""Admin console accounts, sessions and the audit log.

Admins are not app users: they live in their own table, sign in only on the admin console (password
plus an authenticator code) and hold cookie sessions that the app API never accepts. App accounts,
whatever their role, have no admin powers.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    DDL,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    event,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.types import pg_enum


class AdminRole(StrEnum):
    SUPER_ADMIN = "super_admin"  # everything, including managing admins
    SUPPORT = "support"  # day-to-day support and moderation
    VIEWER = "viewer"  # read-only


class AdminAccount(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "admin_accounts"

    email: Mapped[str] = mapped_column(String(254), unique=True)  # always lowercase
    full_name: Mapped[str] = mapped_column(String(100))
    role: Mapped[AdminRole] = mapped_column(pg_enum(AdminRole, "admin_role"))
    # Both stay empty until the admin finishes setting up from their invitation link.
    password_hash: Mapped[str | None] = mapped_column(String(255))
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Authenticator (TOTP) secret, encrypted with ADMIN_SECRET_KEY. The last accepted time step is kept
    # so a code can't be used twice.
    totp_secret: Mapped[str | None] = mapped_column(String(255))
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    # A secret generated while setting up, confirmed by the first code (then moved to totp_secret).
    totp_pending_secret: Mapped[str | None] = mapped_column(String(255))
    # Keyed hashes of the unused one-time recovery codes.
    recovery_codes: Mapped[list[str]] = mapped_column(ARRAY(String(64)), default=list, server_default="{}")

    # Invitation or sign-in reset: a one-time link to set a password and an authenticator.
    setup_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    setup_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    failed_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_ip: Mapped[str | None] = mapped_column(String(64))

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("admin_accounts.id", ondelete="SET NULL")
    )

    @property
    def is_set_up(self) -> bool:
        return self.password_hash is not None and self.totp_secret is not None


class AdminSession(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A signed-in browser. The cookie holds a random token; only its SHA-256 is stored."""

    __tablename__ = "admin_sessions"
    __table_args__ = (Index("ix_admin_sessions_admin", "admin_id", "created_at"),)

    admin_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("admin_accounts.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # absolute limit
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Sensitive actions are allowed until then (an authenticator code was entered again).
    elevated_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(300))


class AdminLoginChallenge(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """The step between a correct password and the authenticator code: single use, short-lived."""

    __tablename__ = "admin_login_challenges"

    admin_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("admin_accounts.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ip: Mapped[str | None] = mapped_column(String(64))


class AdminAuditLog(Base):
    """Every admin action and sign-in event. Append-only: the database refuses updates and deletes.

    Who did it is a snapshot (id and email), not a foreign key, so entries outlive the account and
    no cascade ever needs to touch them.
    """

    __tablename__ = "admin_audit_log"
    __table_args__ = (
        Index("ix_admin_audit_log_created", "created_at"),
        Index("ix_admin_audit_log_target", "target_type", "target_id", "created_at"),
        Index("ix_admin_audit_log_admin", "admin_id", "created_at"),
        Index("ix_admin_audit_log_action", "action", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    admin_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    admin_email: Mapped[str | None] = mapped_column(String(254))
    action: Mapped[str] = mapped_column(String(64))
    target_type: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[str | None] = mapped_column(String(64))
    target_label: Mapped[str | None] = mapped_column(String(200))
    reason: Mapped[str | None] = mapped_column(Text)
    # Before/after values and anything else worth keeping (a removed review's text, a refund amount).
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(300))
    request_id: Mapped[str | None] = mapped_column(String(32))


# The same statements run in the migration; this makes create_all (tests) install them too.
AUDIT_LOG_IMMUTABLE_FUNCTION = """
CREATE OR REPLACE FUNCTION admin_audit_log_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'admin_audit_log is append-only';
END;
$$ LANGUAGE plpgsql
"""
AUDIT_LOG_IMMUTABLE_TRIGGER = """
CREATE TRIGGER admin_audit_log_immutable
BEFORE UPDATE OR DELETE ON admin_audit_log
FOR EACH ROW EXECUTE FUNCTION admin_audit_log_immutable()
"""

event.listen(AdminAuditLog.__table__, "after_create", DDL(AUDIT_LOG_IMMUTABLE_FUNCTION))  # type: ignore[no-untyped-call]
event.listen(AdminAuditLog.__table__, "after_create", DDL(AUDIT_LOG_IMMUTABLE_TRIGGER))  # type: ignore[no-untyped-call]
