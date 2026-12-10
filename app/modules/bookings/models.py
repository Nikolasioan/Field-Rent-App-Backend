import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID, ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.types import pg_enum

if TYPE_CHECKING:
    from app.modules.companies.models import Company
    from app.modules.fields.models import Field
    from app.modules.promotions.models import Promotion


class BookingStatus(StrEnum):
    PENDING_PAYMENT = "pending_payment"  # online payment in progress, slot held until hold_expires_at
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"  # payment never completed


ACTIVE_BOOKING_STATUSES = (BookingStatus.PENDING_PAYMENT, BookingStatus.CONFIRMED)


class PaymentMethod(StrEnum):
    ONLINE = "online"
    ON_SITE = "on_site"


class PaymentStatus(StrEnum):
    UNPAID = "unpaid"
    PAID = "paid"
    REFUNDED = "refunded"


class BookingSource(StrEnum):
    """How the booking reached the venue."""

    APP = "app"  # a player booked in the app
    PHONE = "phone"  # the venue entered it after a call or message
    WALK_IN = "walk_in"  # the venue entered it for someone at the desk


MANUAL_SOURCES = (BookingSource.PHONE, BookingSource.WALK_IN)


class CancelledBy(StrEnum):
    PLAYER = "player"
    COMPANY = "company"
    SYSTEM = "system"


class Booking(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint("end_at > start_at", name="end_after_start"),
        CheckConstraint("price_cents >= 0", name="price_non_negative"),
        CheckConstraint("discount_cents >= 0", name="discount_non_negative"),
        CheckConstraint("promotion_id IS NOT NULL OR discount_cents = 0", name="discount_has_promotion"),
        # The database itself guarantees no double booking, even under concurrent requests.
        ExcludeConstraint(
            ("field_id", "="),
            (text("tstzrange(start_at, end_at, '[)')"), "&&"),
            name="bookings_no_overlap",
            using="gist",
            where=text("status IN ('pending_payment', 'confirmed')"),
        ),
        UniqueConstraint("user_id", "idempotency_key", name="uq_bookings_user_idempotency"),
        Index("ix_bookings_company_start", "company_id", "start_at"),
        Index("ix_bookings_user_start", "user_id", "start_at"),
        Index("ix_bookings_field_start", "field_id", "start_at"),
        Index("ix_bookings_status_start", "status", "start_at"),  # reminder and review-prompt scans
        Index("ix_bookings_series", "series_id", "start_at", postgresql_where=text("series_id IS NOT NULL")),
        Index("ix_bookings_promotion", "promotion_id", postgresql_where=text("promotion_id IS NOT NULL")),
        CheckConstraint("source = 'app' OR user_id IS NULL", name="manual_has_no_player"),
    )

    reference: Mapped[str] = mapped_column(String(12), unique=True)  # short human-friendly code
    field_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("fields.id", ondelete="RESTRICT"))
    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"))
    # The player who booked. NULL for bookings the company entered manually (phone / walk-in).
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )

    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    slot_count: Mapped[int] = mapped_column(Integer, default=1)
    source: Mapped[BookingSource] = mapped_column(
        pg_enum(BookingSource, "booking_source"), default=BookingSource.APP, server_default="app"
    )
    # Weekly bookings the venue entered in one go ("every Tuesday 20:00") share an id, so the rest of
    # the series can be cancelled together.
    series_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # Marked by the venue after the start time when nobody came. Unpaid no-shows earn nothing.
    no_show: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))

    status: Mapped[BookingStatus] = mapped_column(pg_enum(BookingStatus, "booking_status"))
    payment_method: Mapped[PaymentMethod] = mapped_column(pg_enum(PaymentMethod, "payment_method"))
    payment_status: Mapped[PaymentStatus] = mapped_column(
        pg_enum(PaymentStatus, "payment_status"), default=PaymentStatus.UNPAID
    )
    price_cents: Mapped[int] = mapped_column(Integer)  # what the player pays, after any discount
    # The promotion that lowered the price, and by how much (price before it: price + discount).
    promotion_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("promotions.id", ondelete="SET NULL")
    )
    discount_cents: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    currency: Mapped[str] = mapped_column(String(3))
    hold_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Contact snapshot, so the company can reach the customer (and vice versa) for this booking
    customer_name: Mapped[str] = mapped_column(String(100))
    customer_phone: Mapped[str | None] = mapped_column(String(32))
    customer_email: Mapped[str | None] = mapped_column(String(254))
    notes: Mapped[str | None] = mapped_column(Text)  # from the player
    internal_notes: Mapped[str | None] = mapped_column(Text)  # company only

    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by: Mapped[CancelledBy | None] = mapped_column(pg_enum(CancelledBy, "cancelled_by"))
    cancellation_reason: Mapped[str | None] = mapped_column(String(300))

    idempotency_key: Mapped[str | None] = mapped_column(String(64))

    promotion: Mapped["Promotion | None"] = relationship(lazy="raise")
    field: Mapped["Field"] = relationship(lazy="raise")
    company: Mapped["Company"] = relationship(lazy="raise")
