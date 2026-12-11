import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.modules.fields.models import Field


class Amenity(StrEnum):
    PARKING = "parking"
    SHOWERS = "showers"
    CHANGING_ROOMS = "changing_rooms"
    LOCKERS = "lockers"
    CAFE = "cafe"
    EQUIPMENT_RENTAL = "equipment_rental"
    WIFI = "wifi"
    ACCESSIBLE = "accessible"
    FIRST_AID = "first_aid"


class Company(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "companies"
    __table_args__ = (
        CheckConstraint("rating_count >= 0", name="rating_count_non_negative"),
        CheckConstraint("cancellation_hours >= 0 AND cancellation_hours <= 168", name="cancellation_hours_range"),
        Index("ix_companies_coordinates", "latitude", "longitude"),  # "near me" bounding-box filter
    )

    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)

    # Contact
    email: Mapped[str | None] = mapped_column(String(254))
    phone: Mapped[str] = mapped_column(String(32))
    website: Mapped[str | None] = mapped_column(String(300))

    # Location
    address: Mapped[str] = mapped_column(String(200))
    city: Mapped[str] = mapped_column(String(100), index=True)
    postal_code: Mapped[str | None] = mapped_column(String(20))
    country: Mapped[str] = mapped_column(String(2), default="GR")
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Athens")

    # Media (relative storage paths; turned into URLs by the API layer)
    logo_path: Mapped[str | None] = mapped_column(String(200))
    cover_path: Mapped[str | None] = mapped_column(String(200))

    amenities: Mapped[list[str]] = mapped_column(ARRAY(String(32)), default=list)

    # Booking policy
    cancellation_hours: Mapped[int] = mapped_column(Integer, default=24)
    allow_on_site_payment: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_online_payment: Mapped[bool] = mapped_column(Boolean, default=False)

    # Stripe Connect (payouts go straight to the company's own Stripe account)
    stripe_account_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    stripe_charges_enabled: Mapped[bool] = mapped_column(Boolean, default=False)

    # Ratings (denormalised, maintained by the reviews service in the same transaction)
    rating_avg: Mapped[Decimal] = mapped_column(Numeric(3, 2), default=Decimal("0"))
    rating_count: Mapped[int] = mapped_column(Integer, default=0)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    # Moderation by the platform (admin console). A suspended venue is hidden from players and its
    # owner can't show it again until an admin reinstates it.
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    suspension_reason: Mapped[str | None] = mapped_column(String(500))
    # When an admin last checked the venue (new venues wait in the console's "To check" list).
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewed_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("admin_accounts.id", ondelete="SET NULL")
    )

    fields: Mapped[list["Field"]] = relationship(back_populates="company", lazy="raise")

    @property
    def is_suspended(self) -> bool:
        return self.suspended_at is not None

    @property
    def online_payments_ready(self) -> bool:
        return self.allow_online_payment and self.stripe_charges_enabled
