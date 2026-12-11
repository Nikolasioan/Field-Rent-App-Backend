import uuid
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.types import pg_enum
from app.modules.auth.models import SocialIdentity


class UserRole(StrEnum):
    PLAYER = "player"
    OWNER = "owner"  # manages one or more companies
    # Legacy value, kept so the database enum stays valid. It grants nothing: platform administration
    # happens only in the admin console, with its own accounts (app.modules.admin).
    ADMIN = "admin"


SUPPORTED_LOCALES = ("en", "el")


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)  # always lowercase
    # None for accounts that only sign in with Google or Facebook (until they set a password).
    password_hash: Mapped[str | None] = mapped_column(String(255))
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    full_name: Mapped[str] = mapped_column(String(100))
    phone: Mapped[str | None] = mapped_column(String(32))
    role: Mapped[UserRole] = mapped_column(pg_enum(UserRole, "user_role"), default=UserRole.PLAYER)
    # Language of the emails we send ("en" or "el"), taken from the app's language at sign-in.
    locale: Mapped[str] = mapped_column(String(8), default="en", server_default="en")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Explore's "Recommended" order learns from the person's activity unless they turn it off.
    personalization_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    # Bumped on password change / logout-everywhere / deletion: invalidates every issued access token.
    token_version: Mapped[int] = mapped_column(Integer, default=0)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Last day (platform time zone) the person used the app; see app.modules.users.activity.
    last_active_on: Mapped[date | None] = mapped_column(Date)
    # When the account accepted the Terms of Service / Privacy Policy, and which version.
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    terms_version: Mapped[str | None] = mapped_column(String(32))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set by an admin: the account can't sign in until reinstated (is_active is false meanwhile).
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    suspension_reason: Mapped[str | None] = mapped_column(String(500))

    # Always loaded with the user: small, and needed to describe the account's sign-in methods.
    identities: Mapped[list[SocialIdentity]] = relationship(
        lazy="selectin", cascade="all, delete-orphan", passive_deletes=True, order_by=SocialIdentity.created_at
    )

    @property
    def is_owner(self) -> bool:
        return self.role == UserRole.OWNER

    @property
    def email_verified(self) -> bool:
        return self.email_verified_at is not None

    @property
    def has_password(self) -> bool:
        return self.password_hash is not None

    @property
    def providers(self) -> list[str]:
        return [identity.provider.value for identity in self.identities]


class UserActivityDay(Base):
    """One row per person per day they used the app: active users, returning users and retention.

    Only the day is kept, never what they did or when exactly.
    """

    __tablename__ = "user_activity_days"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True, index=True)
