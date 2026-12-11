import uuid
from datetime import date, datetime, time
from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field as PydField
from pydantic import StringConstraints, field_validator, model_validator

from app.core.schemas import ApiDate, RequestModel, ResponseModel, SingleLine
from app.modules.availability.engine import MIDNIGHT, window_minutes

SlotMinutes = Annotated[int, PydField(ge=15, le=480, multiple_of=5)]
StepMinutes = Annotated[int, PydField(ge=5, le=480, multiple_of=5)]
Price = Annotated[int, PydField(ge=0, le=10_000_000)]
Label = Annotated[str, StringConstraints(max_length=60), SingleLine]
Note = Annotated[str, StringConstraints(max_length=120)]


def _clean_time(value: time) -> time:
    if value.tzinfo is not None:
        raise ValueError("Use local wall-clock times without a timezone")
    if value.second or value.microsecond or value.minute % 5:
        raise ValueError("Times must be on a 5-minute boundary")
    return value


class _WindowMixin(RequestModel):
    @model_validator(mode="after")
    def _check_window(self) -> Self:
        start: time | None = getattr(self, "start_time", None)
        end: time | None = getattr(self, "end_time", None)
        if start is None or end is None:
            return self
        _clean_time(start)
        _clean_time(end)
        if start == MIDNIGHT and end == MIDNIGHT:
            pass  # whole day
        elif end != MIDNIGHT and end <= start:
            raise ValueError("end_time must be after start_time (use 00:00 for midnight)")
        slot = getattr(self, "slot_minutes", 60)
        if window_minutes(start, end) < slot:
            raise ValueError("The time window is shorter than one slot")
        if getattr(self, "step_minutes", None) is None:
            self.step_minutes = slot
        return self


class RuleIn(_WindowMixin):
    weekdays: list[Annotated[int, PydField(ge=1, le=7)]] = PydField(min_length=1, max_length=7)
    start_time: time
    end_time: time
    slot_minutes: SlotMinutes = 60
    step_minutes: StepMinutes | None = None  # defaults to slot_minutes (back-to-back slots)
    price_cents: Price | None = None  # defaults to the field's base price
    valid_from: ApiDate | None = None
    valid_until: ApiDate | None = None
    label: Label | None = None
    is_active: bool = True

    @field_validator("weekdays")
    @classmethod
    def _unique_days(cls, v: list[int]) -> list[int]:
        return sorted(set(v))

    @model_validator(mode="after")
    def _check_dates(self) -> Self:
        if self.valid_from and self.valid_until and self.valid_until < self.valid_from:
            raise ValueError("valid_until must be on or after valid_from")
        return self


class RuleOut(ResponseModel):
    id: uuid.UUID
    field_id: uuid.UUID
    weekdays: list[int]
    start_time: time
    end_time: time
    slot_minutes: int
    step_minutes: int
    price_cents: int | None
    valid_from: date | None
    valid_until: date | None
    label: str | None
    is_active: bool


class ExceptionIn(_WindowMixin):
    date: ApiDate
    is_closed: bool = False
    start_time: time | None = None
    end_time: time | None = None
    slot_minutes: SlotMinutes = 60
    step_minutes: StepMinutes | None = None
    price_cents: Price | None = None
    note: Note | None = None

    @model_validator(mode="after")
    def _check_open(self) -> Self:
        if self.is_closed:
            self.start_time = self.end_time = None
        elif self.start_time is None or self.end_time is None:
            raise ValueError("start_time and end_time are required unless the day is closed")
        return self


class ExceptionOut(ResponseModel):
    id: uuid.UUID
    field_id: uuid.UUID
    date: date
    is_closed: bool
    start_time: time | None
    end_time: time | None
    slot_minutes: int
    step_minutes: int
    price_cents: int | None
    note: str | None


class ScheduleOut(ResponseModel):
    rules: list[RuleOut]
    exceptions: list[ExceptionOut]


class SlotStatus(StrEnum):
    AVAILABLE = "available"
    BOOKED = "booked"
    PAST = "past"


class SlotOut(ResponseModel):
    start_at: datetime
    end_at: datetime
    local_start: time
    local_end: time
    price_cents: int  # what a booking of this slot costs, with any deal that applies
    original_price_cents: int | None = None  # the price before a deal, when price_cents has one
    status: SlotStatus


class DayAvailabilityOut(ResponseModel):
    field_id: uuid.UUID
    date: date
    timezone: str
    currency: str
    closed: bool
    note: str | None
    slots: list[SlotOut]
    # A deal that applies only to bookings of at least this many minutes (longer than one slot).
    deal_min_minutes: int | None = None


class DaySummaryOut(ResponseModel):
    date: date
    available: int
    total: int
    closed: bool
