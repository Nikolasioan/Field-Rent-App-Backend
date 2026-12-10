"""Promotions a venue runs to fill quiet hours and win new customers.

Two kinds:

* a **deal** lowers the price of matching slots for everyone, automatically ("20% off weekdays
  14:00-17:00 on Padel Court 1");
* a **code** is typed at checkout ("SUMMER10"), for the people the venue shares it with.

How many times a promotion was used is never stored as a counter: it is the number of active
bookings that carry it. A cancelled booking or a payment hold that ran out gives its use back by
itself, and the count can't drift.
"""

import uuid
from datetime import date, datetime, time
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Time,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.types import pg_enum


class PromotionKind(StrEnum):
    DEAL = "deal"  # automatic, shown to everyone on matching slots
    CODE = "code"  # typed at checkout


class DiscountType(StrEnum):
    PERCENT = "percent"  # discount_value is a percentage, 1-100
    AMOUNT = "amount"  # discount_value is in cents: off each matching slot (deal) or the booking (code)


class Promotion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "promotions"
    __table_args__ = (
        CheckConstraint("(kind = 'code') = (code IS NOT NULL)", name="code_matches_kind"),
        CheckConstraint("discount_value > 0", name="discount_positive"),
        CheckConstraint("discount_type <> 'percent' OR discount_value <= 100", name="percent_at_most_100"),
        CheckConstraint("ends_on IS NULL OR ends_on >= starts_on", name="ends_after_start"),
        CheckConstraint("(start_time IS NULL) = (end_time IS NULL)", name="time_window_complete"),
        CheckConstraint("max_uses IS NULL OR max_uses > 0", name="max_uses_positive"),
        # A code is unique among the venue's promotions that haven't ended, so "SUMMER10" can come
        # back next year.
        Index(
            "uq_promotions_live_code",
            "company_id",
            "code",
            unique=True,
            postgresql_where=text("code IS NOT NULL AND ended_at IS NULL"),
        ),
        Index("ix_promotions_company", "company_id", "starts_on"),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"))
    kind: Mapped[PromotionKind] = mapped_column(pg_enum(PromotionKind, "promotion_kind"))
    name: Mapped[str] = mapped_column(String(60))  # the owner's label, also shown to players for deals
    code: Mapped[str | None] = mapped_column(String(20))  # upper case

    discount_type: Mapped[DiscountType] = mapped_column(pg_enum(DiscountType, "discount_type"))
    discount_value: Mapped[int] = mapped_column(Integer)

    # Venue-local dates, both inclusive. No end: until the owner ends it.
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date | None] = mapped_column(Date)
    # Optional: only slots starting on these ISO weekdays (1 = Monday) and between these local times.
    weekdays: Mapped[list[int] | None] = mapped_column(ARRAY(SmallInteger))
    start_time: Mapped[time | None] = mapped_column(Time)
    end_time: Mapped[time | None] = mapped_column(Time)  # exclusive; 00:00 means midnight
    # Optional: only these fields of the venue. NULL means every field.
    field_ids: Mapped[list[uuid.UUID] | None] = mapped_column(ARRAY(UUID(as_uuid=True)))

    max_uses: Mapped[int | None] = mapped_column(Integer)  # e.g. the first 50 bookings
    once_per_player: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    new_customers_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    min_minutes: Mapped[int | None] = mapped_column(SmallInteger)  # e.g. bookings of 90 minutes or more

    is_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # ended by the owner, for good
    # When nearby players were told about the deal (once per deal, see announcements.py).
    announced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
