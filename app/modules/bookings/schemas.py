import uuid
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Self

from pydantic import AwareDatetime, StringConstraints, model_validator
from pydantic import Field as PydField

from app.core.schemas import Name, Phone, RequestModel, ResponseModel
from app.modules.bookings.models import BookingStatus, CancelledBy, PaymentMethod, PaymentStatus
from app.modules.fields.models import Sport

Notes = Annotated[str, StringConstraints(max_length=500)]
Reason = Annotated[str, StringConstraints(max_length=300)]
SlotCount = Annotated[int, PydField(ge=1, le=8)]


class BookingCreate(RequestModel):
    field_id: uuid.UUID
    start_at: AwareDatetime  # must be exactly the start of an available slot
    slot_count: SlotCount = 1  # consecutive slots, e.g. 2 x 60' = 2 hours
    payment_method: PaymentMethod
    notes: Notes | None = None
    contact_phone: Phone | None = None  # defaults to the profile phone


class OwnerBookingCreate(RequestModel):
    """A booking the company enters itself (phone call, walk-in, recurring team...)."""

    start_at: AwareDatetime
    slot_count: SlotCount = 1
    customer_name: Name
    customer_phone: Phone | None = None
    notes: Notes | None = None
    mark_paid: bool = False


class CancelRequest(RequestModel):
    reason: Reason | None = None


class OwnerCancelRequest(RequestModel):
    reason: Annotated[str, StringConstraints(min_length=3, max_length=300)]


class OwnerBookingUpdate(RequestModel):
    internal_notes: Notes | None = None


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


class BookingOut(ResponseModel):
    id: uuid.UUID
    reference: str
    status: BookingStatus
    payment_method: PaymentMethod
    payment_status: PaymentStatus
    price_cents: int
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
    date_from: date
    date_to: date
    field_id: uuid.UUID | None = None
    include_cancelled: bool = False

    @model_validator(mode="after")
    def _range(self) -> Self:
        if self.date_to < self.date_from:
            raise ValueError("date_to must be on or after date_from")
        if (self.date_to - self.date_from).days > 62:
            raise ValueError("Range can be at most 62 days")
        return self


class DashboardOut(ResponseModel):
    today_bookings: int
    upcoming_7_days: int
    bookings_30_days: int
    revenue_30_days_cents: int
    cancellations_30_days: int
    occupancy_7_days_percent: float  # booked slot-time / offered slot-time over the next 7 days
    currency: str
    rating_avg: float
    rating_count: int
