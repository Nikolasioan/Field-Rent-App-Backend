import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.types import pg_enum


class AuthProvider(StrEnum):
    GOOGLE = "google"
    FACEBOOK = "facebook"


class AuthMethod(StrEnum):
    """How a session was started (shown in the list of signed-in devices)."""

    PASSWORD = "password"  # noqa: S105
    GOOGLE = "google"
    FACEBOOK = "facebook"
    EMAIL_CODE = "email_code"  # signed in right after a password reset or registration


class CodePurpose(StrEnum):
    PASSWORD_RESET = "password_reset"  # noqa: S105
    EMAIL_VERIFICATION = "email_verification"
    EMAIL_CHANGE = "email_change"
    ACCOUNT_DELETION = "account_deletion"


class RefreshToken(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Opaque, rotating refresh token. Only a SHA-256 hash of the token is stored.

    Tokens issued from the same sign-in share a family_id, which is also the session id carried by
    access tokens ("sid"). If an already-rotated token is presented again (a sign of theft), the
    whole family is revoked; revoking a family also invalidates its access tokens immediately.
    """

    __tablename__ = "refresh_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    family_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replaced_by_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    device_name: Mapped[str | None] = mapped_column(String(100))
    session_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    auth_method: Mapped[AuthMethod | None] = mapped_column(pg_enum(AuthMethod, "auth_method"))


class OneTimeCode(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A short numeric code sent by email (password reset, email verification, email change, deletion).

    Only a keyed hash is stored. A code is single-use, expires, and stops working after a few
    wrong guesses. Issuing a new code invalidates the previous one of the same purpose.
    """

    __tablename__ = "one_time_codes"
    __table_args__ = (Index("ix_one_time_codes_user_purpose", "user_id", "purpose"),)

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    purpose: Mapped[CodePurpose] = mapped_column(pg_enum(CodePurpose, "code_purpose"))
    code_hash: Mapped[str] = mapped_column(String(64))
    # Email change: the new address the code was sent to (applied only once the code is confirmed).
    target_email: Mapped[str | None] = mapped_column(String(254))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SocialIdentity(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A Google or Facebook account linked to a user. The provider's user id (subject) is the key,
    never the email: emails can change or be recycled."""

    __tablename__ = "social_identities"
    __table_args__ = (
        UniqueConstraint("provider", "subject", name="uq_social_identities_provider_subject"),
        UniqueConstraint("user_id", "provider", name="uq_social_identities_user_provider"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[AuthProvider] = mapped_column(pg_enum(AuthProvider, "auth_provider"))
    subject: Mapped[str] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(254))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
