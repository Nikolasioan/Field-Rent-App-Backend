import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Self

from pydantic import EmailStr, StringConstraints, model_validator
from pydantic import Field as PydField

from app.core.schemas import ApiDate, ApiDatetime, Name, Phone, RequestModel, ResponseModel
from app.modules.bookings.models import (
    MANUAL_SOURCES,
    BookingSource,
    BookingStatus,
    CancelledBy,
    PaymentMethod,
    PaymentStatus,
)
from app.modules.fields.models import Sport

Email = Annotated[EmailStr, StringConstraints(max_length=254)]
Notes = Annotated[str, StringConstraints(max_length=500)]
Reason = Annotated[str, StringConstraints(max_length=300)]
SlotCount = Annotated[int, PydField(ge=1, le=8)]


class BookingCreate(RequestModel):
    field_id: uuid.UUID
    start_at: ApiDatetime  # must be exactly the start of an available slot
    slot_count: SlotCount = 1  # consecutive slots, e.g. 2 x 60' = 2 hours
    payment_method: PaymentMethod
    notes: Notes | None = None
    contact_phone: Phone | None = None  # defaults to the profile phone
    # A discount code typed at checkout. The server decides the price; see promotions/service.py.
    promo_code: Annotated[str, StringConstraints(min_length=1, max_length=40)] | None = None


# A price the venue agreed with the customer, for the whole booking (not per slot).
PriceCents = Annotated[int, PydField(ge=0, le=10_000_000)]
SeriesWeeks = Annotated[int, PydField(ge=2, le=26)]


class OwnerBookingCreate(RequestModel):
    """A booking the company enters itself (phone call or walk-in)."""

    start_at: ApiDatetime
    slot_count: SlotCount = 1
    source: BookingSource = BookingSource.PHONE
    customer_name: Name
    customer_phone: Phone | None = None
    customer_email: Email | None = None
    notes: Notes | None = None
    mark_paid: bool = False
    # Leave empty to charge the field's own prices for the chosen time.
    price_cents: PriceCents | None = None
    # Email the customer a confirmation (needs customer_email).
    send_confirmation: bool = False

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.source not in MANUAL_SOURCES:
            raise ValueError("source must be phone or walk_in")
        if self.send_confirmation and not self.customer_email:
            raise ValueError("customer_email is needed to send a confirmation")
        return self


class OwnerSeriesCreate(OwnerBookingCreate):
    """The same time every week, for a regular team: "every Tuesday 20:00 for 10 weeks"."""

    weeks: SeriesWeeks
    # When some weeks are taken or closed: create the free ones (true) or nothing at all (false).
    skip_unavailable: bool = False


class OccurrenceProblem(StrEnum):
    TAKEN = "taken"  # someone already booked (part of) that time
    NOT_OFFERED = "not_offered"  # the field isn't open at that time that week (closed day, other hours)
    PAST = "past"


class OccurrenceOut(ResponseModel):
    start_at: datetime
    end_at: datetime
    price_cents: int
    problem: OccurrenceProblem | None


class SeriesPreviewOut(ResponseModel):
    occurrences: list[OccurrenceOut]
    available: int
    total_cents: int  # of the available weeks


class CancelRequest(RequestModel):
    reason: Reason | None = None


class CancelScope(StrEnum):
    THIS = "this"
    FOLLOWING = "following"  # this booking and every later one of its weekly series


class OwnerCancelRequest(RequestModel):
    reason: Annotated[str, StringConstraints(min_length=3, max_length=300)]
    scope: CancelScope = CancelScope.THIS


class OwnerBookingUpdate(RequestModel):
    """Only the fields sent are changed. Customer details and price only for bookings the venue
    entered itself: a player's own booking keeps what the player gave and paid."""

    internal_notes: Notes | None = None
    customer_name: Name | None = None
    customer_phone: Phone | None = None
    customer_email: Email | None = None
    price_cents: PriceCents | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if "customer_name" in self.model_fields_set and self.customer_name is None:
            raise ValueError("customer_name can't be empty")
        if "price_cents" in self.model_fields_set and self.price_cents is None:
            raise ValueError("price_cents can't be empty")
        return self


class BookingScope(StrEnum):
    UPCOMING = "upcoming"
    PAST = "past"
    CANCELLED = "cancelled"


class BookingFieldOut(ResponseModel):
    id: uuid.UUID
    name: str
    sport: Sport
    is_indoor: bool
    photo_url: str | None


class BookingCompanyOut(ResponseModel):
    id: uuid.UUID
    name: str
    phone: str
    email: str | None
    address: str
    city: str
    latitude: float | None
    longitude: float | None
    logo_url: str | None
    timezone: str


class BookingCustomerOut(ResponseModel):
    name: str
    phone: str | None
    email: str | None
    is_registered: bool


class BookingPromotionOut(ResponseModel):
    id: uuid.UUID
    name: str
    code: str | None


class BookingOut(ResponseModel):
    id: uuid.UUID
    reference: str
    status: BookingStatus
    payment_method: PaymentMethod
    payment_status: PaymentStatus
    price_cents: int
    discount_cents: int = 0  # taken off by a promotion; the price before it is price + discount
    promotion: BookingPromotionOut | None = None
    currency: str
    start_at: datetime
    end_at: datetime
    slot_count: int
    hold_expires_at: datetime | None
    notes: str | None
    field: BookingFieldOut
    company: BookingCompanyOut
    customer: BookingCustomerOut
    cancellation_deadline: datetime | None
    can_cancel: bool
    can_review: bool
    cancelled_at: datetime | None
    cancelled_by: CancelledBy | None
    cancellation_reason: str | None
    created_at: datetime


class OwnerBookingOut(BookingOut):
    internal_notes: str | None
    created_by_company: bool
    source: BookingSource
    series_id: uuid.UUID | None
    series_remaining: int  # later active bookings of the same weekly series
    no_show: bool
    can_mark_no_show: bool


class OwnerSeriesCreatedOut(ResponseModel):
    bookings: list[OwnerBookingOut]
    skipped: list[OccurrenceOut]


class OwnerCancelOut(ResponseModel):
    booking: OwnerBookingOut
    cancelled: int  # how many bookings were cancelled (more than one for a series)


class CustomerOut(ResponseModel):
    """Someone who booked at the venue before: for quick filling of manual bookings and the
    regular-customers list."""

    name: str
    phone: str | None
    email: str | None
    is_registered: bool
    bookings: int
    no_shows: int
    spent_cents: int
    last_booking_at: datetime


class PaymentSheetOut(ResponseModel):
    """Everything the Android Stripe PaymentSheet needs."""

    payment_intent_client_secret: str
    publishable_key: str
    amount_cents: int
    currency: str


class BookingCreatedOut(ResponseModel):
    booking: BookingOut
    payment: PaymentSheetOut | None


class OwnerBookingsQuery(RequestModel):
    date_from: ApiDate
    date_to: ApiDate
    field_id: uuid.UUID | None = None
    include_cancelled: bool = False

    @model_validator(mode="after")
    def _range(self) -> Self:
        if self.date_to < self.date_from:
            raise ValueError("date_to must be on or after date_from")
        if (self.date_to - self.date_from).days > 62:
            raise ValueError("Range can be at most 62 days")
        return self
