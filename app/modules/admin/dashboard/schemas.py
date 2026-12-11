import uuid
from datetime import date

from app.core.schemas import ResponseModel
from app.modules.fields.models import Sport


class Metric(ResponseModel):
    """A number for the period and the same number for the period before it."""

    current: int
    previous: int


class UsersBlock(ResponseModel):
    total: int
    players: int
    owners: int
    suspended: int
    unverified: int
    new: Metric


class VenuesBlock(ResponseModel):
    visible: int
    hidden: int
    suspended: int
    to_check: int
    fields: int
    online_payments_ready: int


class BookingsBlock(ResponseModel):
    created: Metric
    confirmed: Metric
    cancelled: Metric
    booked_value_cents: Metric
    app_share_percent: int  # booked in the app (vs phone and walk-in), of the confirmed ones


class PaymentsBlock(ResponseModel):
    card_volume_cents: Metric
    refunded_cents: Metric
    failed: Metric
    platform_fee_percent: float
    estimated_fees_cents: int


class DayPoint(ResponseModel):
    day: date
    sign_ups: int
    bookings: int
    booked_value_cents: int


class SportShare(ResponseModel):
    sport: Sport
    bookings: int


class TopVenue(ResponseModel):
    id: uuid.UUID
    name: str
    city: str
    bookings: int
    booked_value_cents: int


class AttentionBlock(ResponseModel):
    venues_to_check: int
    low_reviews_7d: int
    failed_payments_7d: int
    suspended_users: int


class DashboardOut(ResponseModel):
    days: int
    timezone: str
    currency: str
    users: UsersBlock
    venues: VenuesBlock
    bookings: BookingsBlock
    payments: PaymentsBlock
    series: list[DayPoint]
    sports: list[SportShare]
    top_venues: list[TopVenue]
    attention: AttentionBlock
