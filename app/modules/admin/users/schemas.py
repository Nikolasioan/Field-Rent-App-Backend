import uuid
from datetime import datetime
from enum import StrEnum

from app.core.schemas import RequestModel, ResponseModel, SearchText
from app.modules.admin.bookings.schemas import BookingItemOut
from app.modules.admin.schemas import ListQuery, Reason
from app.modules.auth.schemas import SessionOut
from app.modules.users.models import UserRole


class UserStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    UNVERIFIED = "unverified"
    DELETED = "deleted"


class UserSort(StrEnum):
    NEWEST = "newest"
    OLDEST = "oldest"
    LAST_SIGN_IN = "last_sign_in"
    NAME = "name"


class UserFilters(ListQuery):
    q: SearchText | None = None
    role: UserRole | None = None
    status: UserStatus | None = None
    sort: UserSort = UserSort.NEWEST


class UserItemOut(ResponseModel):
    id: uuid.UUID
    email: str
    full_name: str
    phone: str | None
    role: UserRole
    status: UserStatus
    email_verified: bool
    providers: list[str]
    created_at: datetime
    last_login_at: datetime | None


class UserStatsOut(ResponseModel):
    bookings: int
    upcoming: int
    cancelled_by_player: int
    no_shows: int
    paid_cents: int
    reviews: int


class OwnedVenueOut(ResponseModel):
    id: uuid.UUID
    name: str
    city: str
    is_active: bool
    is_suspended: bool


class UserReviewOut(ResponseModel):
    id: uuid.UUID
    company_id: uuid.UUID
    company_name: str
    rating: int
    comment: str | None
    created_at: datetime


class UserDetailOut(UserItemOut):
    locale: str
    has_password: bool
    suspended_at: datetime | None
    suspension_reason: str | None
    deleted_at: datetime | None
    terms_version: str | None
    terms_accepted_at: datetime | None
    stats: UserStatsOut
    venues: list[OwnedVenueOut]
    sessions: list[SessionOut]
    recent_bookings: list[BookingItemOut]
    reviews: list[UserReviewOut]


class SuspendIn(RequestModel):
    reason: Reason
    notify: bool = True  # email the person (with the reason)


class ReinstateIn(RequestModel):
    reason: Reason
    notify: bool = True
