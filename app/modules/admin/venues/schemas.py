import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import Field

from app.core.schemas import RequestModel, ResponseModel, SearchText
from app.modules.admin.schemas import ListQuery, Reason
from app.modules.admin.users.schemas import UserItemOut
from app.modules.companies.models import Amenity
from app.modules.fields.models import Sport, Surface


class VenueStatus(StrEnum):
    VISIBLE = "visible"
    HIDDEN = "hidden"  # hidden by the owner
    SUSPENDED = "suspended"  # suspended by an admin
    TO_CHECK = "to_check"  # never checked by an admin


class VenueSort(StrEnum):
    NEWEST = "newest"
    NAME = "name"
    RATING = "rating"
    LOWEST_RATING = "lowest_rating"


class VenueFilters(ListQuery):
    q: SearchText | None = None
    status: VenueStatus | None = None
    sport: Sport | None = None
    owner_id: uuid.UUID | None = None
    sort: VenueSort = VenueSort.NEWEST


class VenueItemOut(ResponseModel):
    id: uuid.UUID
    name: str
    city: str
    address: str
    logo_url: str | None
    owner_id: uuid.UUID
    owner_name: str
    owner_email: str
    is_active: bool
    is_suspended: bool
    reviewed_at: datetime | None
    rating_avg: float
    rating_count: int
    field_count: int
    sports: list[Sport]
    online_payments_ready: bool
    created_at: datetime


class VenueFieldOut(ResponseModel):
    id: uuid.UUID
    name: str
    sport: Sport
    surface: Surface
    is_indoor: bool
    has_lighting: bool
    players_per_side: int | None
    base_price_cents: int
    is_active: bool
    photo_count: int


class VenueStatsOut(ResponseModel):
    bookings_30d: int
    revenue_30d_cents: int
    cancelled_30d: int
    no_shows_30d: int
    upcoming: int
    leagues: int
    promotions_active: int


class VenueDetailOut(VenueItemOut):
    description: str | None
    phone: str
    email: str | None
    website: str | None
    postal_code: str | None
    country: str
    timezone: str
    latitude: float | None
    longitude: float | None
    cover_url: str | None
    amenities: list[Amenity]
    cancellation_hours: int
    allow_on_site_payment: bool
    allow_online_payment: bool
    stripe_account_id: str | None
    stripe_charges_enabled: bool
    suspended_at: datetime | None
    suspension_reason: str | None
    reviewed_by_name: str | None
    owner: UserItemOut
    fields: list[VenueFieldOut]
    stats: VenueStatsOut
    currency: str


class CheckedIn(RequestModel):
    note: str | None = Field(default=None, max_length=500)


class VenueSuspendIn(RequestModel):
    reason: Reason
    # Upcoming bookings: cancel and refund them (players and the venue are told), or keep them.
    cancel_upcoming_bookings: bool = False
    notify: bool = True


class VenueReinstateIn(RequestModel):
    reason: Reason
    make_visible: bool = True  # show it to players again at once, or leave that to the owner
    notify: bool = True
