from datetime import date

from app.core.schemas import ResponseModel


class DayNumbers(ResponseModel):
    """What happened on one day (platform time zone)."""

    signed_up: int
    active_users: int
    returning_users: int  # active that day and signed up on an earlier day
    bookings: int  # confirmed bookings made that day
    booked_value_cents: int
    first_bookings: int  # people who booked for the very first time


class ActiveUsers(ResponseModel):
    daily: int  # today
    weekly: int  # last 7 days, today included
    monthly: int  # last 30 days
    # Average daily active users over the last 30 days, as a share of monthly active users: how
    # many days a month a typical user opens the app (20% ≈ 6 days).
    stickiness_percent: int


class ActivityPoint(ResponseModel):
    day: date
    new_users: int  # signed up that day
    returning_users: int


class Activation(ResponseModel):
    """Of the players who signed up in the period (and have had a full week since), how many made a
    booking within their first 7 days."""

    signed_up: int
    booked_in_first_week: int
    percent: int


class SignUpMethod(ResponseModel):
    method: str  # email, google, facebook
    users: int


class RetentionCohort(ResponseModel):
    """People who signed up in one week, and the share of them who used the app in each later week
    (week 1 = the week after they signed up)."""

    week_start: date
    users: int
    weeks: list[int]  # percent active in week 1, 2, … (only weeks that have started)


class Bookers(ResponseModel):
    bookers: int  # people who made at least one confirmed booking in the app in the period
    repeat_bookers: int  # … two or more
    repeat_percent: int
    returning_bookers: int  # had also booked before the period
    bookings_per_booker: float


class Health(ResponseModel):
    bookings: int  # made in the period (expired holds left out)
    cancelled_by_player: int
    cancelled_by_venue: int
    cancelled_by_platform: int
    cancellation_percent: int
    no_show_percent: int  # of confirmed bookings that have already started
    venues_with_bookings: int  # live venues with a confirmed booking made in the period
    live_venues: int


class PeakCell(ResponseModel):
    weekday: int  # 0 = Monday
    hour: int
    bookings: int


class CityNumbers(ResponseModel):
    city: str
    venues: int
    bookings: int
    booked_value_cents: int


class GrowthOut(ResponseModel):
    days: int
    timezone: str
    currency: str
    today: DayNumbers
    yesterday: DayNumbers
    active: ActiveUsers
    activity: list[ActivityPoint]
    activation: Activation
    sign_up_methods: list[SignUpMethod]
    retention: list[RetentionCohort]
    bookers: Bookers
    health: Health
    peak_hours: list[PeakCell]
    cities: list[CityNumbers]
