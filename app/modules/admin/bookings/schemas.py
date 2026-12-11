import uuid
from datetime import datetime

from pydantic import Field

from app.core.schemas import ApiDate, RequestModel, ResponseModel, SearchText
from app.modules.admin.schemas import ListQuery, Reason
from app.modules.bookings.models import BookingSource, BookingStatus, CancelledBy, PaymentMethod, PaymentStatus
from app.modules.fields.models import Sport
from app.modules.payments.models import PaymentState


class BookingItemOut(ResponseModel):
    id: uuid.UUID
    reference: str
    company_id: uuid.UUID
    company_name: str
    field_name: str
    sport: Sport
    timezone: str
    start_at: datetime
    end_at: datetime
    status: BookingStatus
    source: BookingSource
    payment_method: PaymentMethod
    payment_status: PaymentStatus
    price_cents: int
    currency: str
    customer_name: str
    customer_email: str | None
    user_id: uuid.UUID | None
    no_show: bool
    created_at: datetime


class PaymentOut(ResponseModel):
    id: uuid.UUID
    booking_id: uuid.UUID
    provider: str
    provider_payment_id: str
    amount_cents: int
    refunded_cents: int
    currency: str
    state: PaymentState
    failure_message: str | None
    created_at: datetime
    updated_at: datetime


class PaymentItemOut(PaymentOut):
    booking_reference: str
    company_id: uuid.UUID
    company_name: str
    customer_name: str


class BookingDetailOut(BookingItemOut):
    field_id: uuid.UUID
    slot_count: int
    customer_phone: str | None
    notes: str | None
    discount_cents: int
    promotion_name: str | None
    cancelled_at: datetime | None
    cancelled_by: CancelledBy | None
    cancellation_reason: str | None
    hold_expires_at: datetime | None
    series_id: uuid.UUID | None
    owner_id: uuid.UUID
    owner_name: str
    company_phone: str
    company_email: str | None
    payments: list[PaymentOut]
    refundable_cents: int
    can_cancel: bool


class BookingFilters(ListQuery):
    q: SearchText | None = None
    status: BookingStatus | None = None
    payment_status: PaymentStatus | None = None
    payment_method: PaymentMethod | None = None
    source: BookingSource | None = None
    company_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    date_from: ApiDate | None = None  # start date, in UTC days
    date_to: ApiDate | None = None


class PaymentFilters(ListQuery):
    q: SearchText | None = None
    state: PaymentState | None = None
    date_from: ApiDate | None = None
    date_to: ApiDate | None = None


class AdminCancelIn(RequestModel):
    reason: Reason


class RefundIn(RequestModel):
    # Empty: everything that hasn't been refunded yet.
    amount_cents: int | None = Field(default=None, ge=1, le=10_000_000)
    reason: Reason
