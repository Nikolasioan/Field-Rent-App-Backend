"""Opening schedule of a field.

* AvailabilityRule: a recurring weekly window, e.g. "Mon–Fri 17:00–23:00, 60' slots, €50",
  optionally limited to a date range (summer schedule, season, ...).
* AvailabilityException: a specific date that overrides the weekly rules, either closed all day
  (holiday, maintenance) or open with its own custom windows.

Times are local wall-clock times in the company's timezone; slots are converted to UTC when
generated, so DST changes are handled correctly.
"""

import uuid
from datetime import date, time

from sqlalchemy import Boolean, CheckConstraint, Date, ForeignKey, Integer, SmallInteger, String, Time
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

_SLOT_CHECKS = (
    CheckConstraint("slot_minutes BETWEEN 15 AND 480", name="slot_minutes_range"),
    CheckConstraint("step_minutes BETWEEN 5 AND 480", name="step_minutes_range"),
    CheckConstraint("price_cents IS NULL OR price_cents BETWEEN 0 AND 10000000", name="price_range"),
)


class AvailabilityRule(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "availability_rules"
    __table_args__ = (
        *_SLOT_CHECKS,
        CheckConstraint("valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from", name="valid_range"),
    )

    field_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("fields.id", ondelete="CASCADE"), index=True
    )
    # ISO weekday numbers, 1 = Monday ... 7 = Sunday
    weekdays: Mapped[list[int]] = mapped_column(ARRAY(SmallInteger))
    start_time: Mapped[time] = mapped_column(Time)
    # 00:00 means midnight at the end of the day
    end_time: Mapped[time] = mapped_column(Time)
    slot_minutes: Mapped[int] = mapped_column(Integer)  # how long one booking slot lasts
    step_minutes: Mapped[int] = mapped_column(Integer)  # how often a slot starts (== slot_minutes normally)
    price_cents: Mapped[int | None] = mapped_column(Integer)  # None = the field's base price
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    label: Mapped[str | None] = mapped_column(String(60))  # e.g. "Evening peak"
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class AvailabilityException(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "availability_exceptions"
    __table_args__ = (
        *_SLOT_CHECKS,
        CheckConstraint("is_closed OR (start_time IS NOT NULL AND end_time IS NOT NULL)", name="open_needs_times"),
    )

    field_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("fields.id", ondelete="CASCADE"), index=True
    )
    date: Mapped[date] = mapped_column(Date, index=True)
    is_closed: Mapped[bool] = mapped_column(Boolean, default=False)
    start_time: Mapped[time | None] = mapped_column(Time)
    end_time: Mapped[time | None] = mapped_column(Time)
    slot_minutes: Mapped[int] = mapped_column(Integer, default=60)
    step_minutes: Mapped[int] = mapped_column(Integer, default=60)
    price_cents: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(String(120))  # shown to players, e.g. "Christmas"
