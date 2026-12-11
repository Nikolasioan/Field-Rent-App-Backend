import uuid
from datetime import date, datetime, time
from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field as PydField
from pydantic import StringConstraints, field_validator, model_validator

from app.core.schemas import ApiDate, ApiDatetime, RequestModel, ResponseModel, SingleLine
from app.modules.availability.engine import MIDNIGHT
from app.modules.bookings.schemas import SlotCount
from app.modules.promotions.models import DiscountType, PromotionKind
from app.modules.promotions.rules import PromotionState

PromotionName = Annotated[str, StringConstraints(min_length=2, max_length=60), SingleLine]
# What people type: letters, digits and dashes. Stored upper case.
CODE_PATTERN = r"^[A-Za-z0-9-]{3,20}$"
CodeText = Annotated[str, StringConstraints(pattern=CODE_PATTERN)]
# Anything typed at checkout: checked for shape here, so junk never reaches the database.
TypedCode = Annotated[str, StringConstraints(min_length=1, max_length=40)]

MAX_PERCENT = 100
MAX_AMOUNT_CENTS = 100_000
MAX_RUN_DAYS = 2 * 366


def normalize_code(value: str) -> str:
    return value.strip().replace(" ", "").upper()


class PromotionIn(RequestModel):
    kind: PromotionKind
    name: PromotionName
    code: CodeText | None = None
    discount_type: DiscountType
    discount_value: Annotated[int, PydField(ge=1, le=MAX_AMOUNT_CENTS)]
    starts_on: ApiDate
    ends_on: ApiDate | None = None
    weekdays: list[Annotated[int, PydField(ge=1, le=7)]] | None = PydField(default=None, max_length=7)
    start_time: time | None = None
    end_time: time | None = None
    field_ids: list[uuid.UUID] | None = PydField(default=None, max_length=50)
    max_uses: Annotated[int, PydField(ge=1, le=100_000)] | None = None
    once_per_player: bool = False
    new_customers_only: bool = False
    min_minutes: Annotated[int, PydField(ge=15, le=600, multiple_of=5)] | None = None

    @field_validator("code")
    @classmethod
    def _upper(cls, v: str | None) -> str | None:
        return normalize_code(v) if v is not None else None

    @field_validator("weekdays")
    @classmethod
    def _days(cls, v: list[int] | None) -> list[int] | None:
        # Every day is the same as no restriction.
        return None if not v or len(set(v)) == 7 else sorted(set(v))

    @field_validator("field_ids")
    @classmethod
    def _fields(cls, v: list[uuid.UUID] | None) -> list[uuid.UUID] | None:
        return list(dict.fromkeys(v)) if v else None

    @field_validator("start_time", "end_time")
    @classmethod
    def _clock(cls, v: time | None) -> time | None:
        if v is None:
            return v
        if v.tzinfo is not None:
            raise ValueError("Use local wall-clock times without a timezone")
        if v.second or v.microsecond or v.minute % 5:
            raise ValueError("Times must be on a 5-minute boundary")
        return v

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.kind == PromotionKind.CODE and not self.code:
            raise ValueError("A discount code needs a code")
        if self.kind == PromotionKind.DEAL:
            self.code = None
        if self.discount_type == DiscountType.PERCENT and self.discount_value > MAX_PERCENT:
            raise ValueError("A percentage can be at most 100")
        if self.ends_on is not None:
            if self.ends_on < self.starts_on:
                raise ValueError("ends_on must be on or after starts_on")
            if (self.ends_on - self.starts_on).days > MAX_RUN_DAYS:
                raise ValueError("A promotion can run for at most two years")
        if (self.start_time is None) != (self.end_time is None):
            raise ValueError("Give both start_time and end_time, or neither")
        if self.start_time is not None and self.end_time is not None:
            if self.start_time == MIDNIGHT and self.end_time == MIDNIGHT:
                self.start_time = self.end_time = None  # the whole day
            elif self.end_time != MIDNIGHT and self.end_time <= self.start_time:
                raise ValueError("end_time must be after start_time (use 00:00 for midnight)")
        return self


class PromotionOut(ResponseModel):
    id: uuid.UUID
    company_id: uuid.UUID
    kind: PromotionKind
    name: str
    code: str | None
    discount_type: DiscountType
    discount_value: int
    starts_on: date
    ends_on: date | None
    weekdays: list[int] | None
    start_time: time | None
    end_time: time | None
    field_ids: list[uuid.UUID] | None
    max_uses: int | None
    once_per_player: bool
    new_customers_only: bool
    min_minutes: int | None
    state: PromotionState
    # Bookings that carry it and still count: confirmed, or waiting for payment.
    uses: int
    discount_given_cents: int  # confirmed bookings only
    revenue_cents: int  # what those bookings paid or owe, after the discount
    ended_at: datetime | None
    created_at: datetime


class DealOut(ResponseModel):
    """An automatic deal as players see it on the venue page and its cards."""

    id: uuid.UUID
    name: str
    discount_type: DiscountType
    discount_value: int
    starts_on: date
    ends_on: date | None
    weekdays: list[int] | None
    start_time: time | None
    end_time: time | None
    field_ids: list[uuid.UUID] | None
    min_minutes: int | None
    new_customers_only: bool


# --- Price at checkout ---------------------------------------------------------------------------


class QuoteIn(RequestModel):
    field_id: uuid.UUID
    start_at: ApiDatetime
    slot_count: SlotCount = 1
    promo_code: TypedCode | None = None


class CodeStatus(StrEnum):
    APPLIED = "applied"
    # The code is valid, but the deal already on these slots saves more: the deal is kept.
    BETTER_DEAL = "better_deal"


class AppliedPromotionOut(ResponseModel):
    id: uuid.UUID
    kind: PromotionKind
    name: str
    code: str | None
    discount_type: DiscountType
    discount_value: int


class QuoteOut(ResponseModel):
    list_price_cents: int  # before any discount
    discount_cents: int
    price_cents: int  # what the player pays
    currency: str
    promotion: AppliedPromotionOut | None
    code_status: CodeStatus | None  # only when a code was sent and accepted


# --- Results -------------------------------------------------------------------------------------


class Verdict(StrEnum):
    TOO_EARLY = "too_early"  # under a week, or fewer than 3 uses: nothing to say yet
    PAYING_OFF = "paying_off"  # deal: the covered hours earn more than before, after the discount
    NOT_PAYING_OFF = "not_paying_off"  # deal: the discount costs more than the extra bookings bring
    BRINGING_NEW = "bringing_new"  # code: at least a third of the people who used it were new
    MOSTLY_REGULARS = "mostly_regulars"  # code: mainly people who came anyway


class HoursComparisonOut(ResponseModel):
    """A deal's hours (its fields, days and times) while it ran, against the same hours just before
    it started, over the same length of time. "Other hours" is everything else at the same fields:
    if it changed as much, the season (not the deal) made the difference."""

    has_before: bool  # false when the fields weren't open yet before the deal: nothing to compare
    before_start: date
    before_end: date  # exclusive
    weeks: float  # how long each side is
    occupancy_before_percent: float
    occupancy_during_percent: float
    bookings_before: int
    bookings_during: int
    revenue_before_cents: int  # after discounts
    revenue_during_cents: int
    other_occupancy_before_percent: float
    other_occupancy_during_percent: float
    # Revenue of the deal's hours now minus before: what it added after paying for the discount.
    extra_revenue_cents: int


class CustomersEffectOut(ResponseModel):
    customers: int  # different people who booked with it
    new: int  # their first booking at the venue was with it
    returning: int  # had booked before
    # New customers who booked again later without any promotion, and what those bookings brought.
    came_back: int
    came_back_bookings: int
    came_back_revenue_cents: int


class PromotionResultOut(ResponseModel):
    promotion: PromotionOut
    measured_from: date
    measured_until: date  # exclusive; today while it's running
    bookings: int  # confirmed bookings with it (played or still to play)
    revenue_cents: int  # what they brought, after the discount
    discount_cents: int  # what the discount cost
    customers: CustomersEffectOut
    hours: HoursComparisonOut | None  # deals only
    verdict: Verdict
