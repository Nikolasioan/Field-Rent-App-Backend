import uuid
from datetime import date, datetime

from app.core.schemas import ResponseModel
from app.modules.bookings.models import BookingSource
from app.modules.bookings.schemas import CustomerOut
from app.modules.fields.models import Sport
from app.modules.insights.periods import Granularity, Period
from app.modules.reviews.schemas import ReviewOut


class TodayOut(ResponseModel):
    """The owner's home screen: today at a glance, and what needs doing."""

    today_bookings: int
    today_revenue_cents: int
    today_occupancy_percent: float
    today_free_slots: int  # slots still free later today, across the venue's fields
    upcoming_week: int
    to_collect_cents: int  # played, pay-at-venue bookings not marked paid (last 90 days)
    to_collect_count: int
    reviews_awaiting_reply: int
    currency: str
    rating_avg: float
    rating_count: int
    # Kept for older app versions
    bookings_month: int
    revenue_month_cents: int
    cancellations_month: int
    occupancy_week_percent: float


class Metric(ResponseModel):
    value: float
    previous: float | None  # same stretch of the previous period; None when there's nothing to compare


class SummaryOut(ResponseModel):
    revenue_cents: Metric
    bookings: Metric
    occupancy_percent: Metric
    hours_booked: Metric
    avg_booking_cents: Metric
    cancellation_rate_percent: Metric
    no_show_rate_percent: Metric
    cancellations: int
    cancelled_by_players: int
    cancelled_by_venue: int
    no_shows: int
    # Already booked for the rest of a running period
    upcoming_bookings: int
    upcoming_revenue_cents: int


class PaymentsOut(ResponseModel):
    online_cents: int  # paid in the app
    at_venue_cents: int  # paid at the venue
    to_collect_cents: int  # pay at the venue, not marked paid yet
    lost_to_no_shows_cents: int  # unpaid bookings nobody came to


class ChannelOut(ResponseModel):
    source: BookingSource
    bookings: int
    revenue_cents: int


class BucketOut(ResponseModel):
    start: date
    end: date  # exclusive
    revenue_cents: int  # played
    upcoming_revenue_cents: int  # booked, still to be played
    bookings: int


class HeatCellOut(ResponseModel):
    weekday: int  # 1 = Monday
    hour: int  # local hour, 0-23
    offered_minutes: int
    booked_minutes: int


class FieldStatsOut(ResponseModel):
    field_id: uuid.UUID
    name: str
    sport: Sport
    is_active: bool
    revenue_cents: int
    bookings: int
    hours_booked: float
    occupancy_percent: float


class CustomersOut(ResponseModel):
    total: int
    new: int  # first booking at the venue in this period
    returning: int
    top: list[CustomerOut]


class ReviewsOut(ResponseModel):
    rating_avg: float
    rating_count: int
    period_avg: float | None
    period_count: int
    distribution: dict[int, int]
    awaiting_reply: int
    latest: list[ReviewOut]


class InsightsOut(ResponseModel):
    period: Period
    start: date
    end: date  # exclusive
    is_current: bool
    # Until when "so far" numbers count (now for a running period, the end otherwise)
    measured_until: datetime
    previous_start: date
    previous_end: date
    timezone: str
    currency: str
    field_id: uuid.UUID | None
    granularity: Granularity
    summary: SummaryOut
    payments: PaymentsOut
    channels: list[ChannelOut]
    series: list[BucketOut]
    heatmap: list[HeatCellOut]
    fields: list[FieldStatsOut]
    customers: CustomersOut
    reviews: ReviewsOut
