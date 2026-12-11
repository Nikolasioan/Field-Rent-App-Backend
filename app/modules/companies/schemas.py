import uuid
import zoneinfo
from typing import Annotated

from pydantic import AnyHttpUrl, EmailStr, StringConstraints, field_validator
from pydantic import Field as PydField

from app.core.schemas import LongText, Phone, RequestModel, ResponseModel, SingleLine
from app.modules.companies.models import Amenity
from app.modules.fields.models import Sport
from app.modules.fields.schemas import FieldOut
from app.modules.promotions.schemas import DealOut
from app.modules.recommendations.schemas import RecommendationOut

CompanyName = Annotated[str, StringConstraints(min_length=2, max_length=120), SingleLine]
Address = Annotated[str, StringConstraints(min_length=3, max_length=200), SingleLine]
City = Annotated[str, StringConstraints(min_length=2, max_length=100), SingleLine]
PostalCode = Annotated[str, StringConstraints(max_length=20, pattern=r"^[A-Za-z0-9 \-]+$")]
Country = Annotated[str, StringConstraints(min_length=2, max_length=2, pattern=r"^[A-Z]{2}$")]
Latitude = Annotated[float, PydField(ge=-90, le=90)]
Longitude = Annotated[float, PydField(ge=-180, le=180)]
CancellationHours = Annotated[int, PydField(ge=0, le=168)]

_TIMEZONES = zoneinfo.available_timezones()


def _validate_timezone(value: str | None) -> str | None:
    if value is not None and value not in _TIMEZONES:
        raise ValueError("Unknown timezone")
    return value


def _validate_website(value: AnyHttpUrl | None) -> AnyHttpUrl | None:
    if value is not None and len(str(value)) > 300:
        raise ValueError("Website URL is too long")
    return value


ClosureReason = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]


class _CompanyWritable(RequestModel):
    @field_validator("timezone", check_fields=False)
    @classmethod
    def _tz(cls, v: str | None) -> str | None:
        return _validate_timezone(v)

    @field_validator("amenities", check_fields=False)
    @classmethod
    def _unique_amenities(cls, v: list[Amenity] | None) -> list[Amenity] | None:
        return list(dict.fromkeys(v)) if v is not None else None

    @field_validator("website", check_fields=False)
    @classmethod
    def _website(cls, v: AnyHttpUrl | None) -> AnyHttpUrl | None:
        return _validate_website(v)


class CompanyCreate(_CompanyWritable):
    name: CompanyName
    description: LongText | None = None
    email: EmailStr | None = None
    phone: Phone
    website: AnyHttpUrl | None = None
    address: Address
    city: City
    postal_code: PostalCode | None = None
    country: Country = "GR"
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    timezone: str = "Europe/Athens"
    amenities: list[Amenity] = PydField(default_factory=list, max_length=len(Amenity))
    cancellation_hours: CancellationHours = 24
    allow_on_site_payment: bool = True
    allow_online_payment: bool = False


class CompanyUpdate(_CompanyWritable):
    name: CompanyName | None = None
    description: LongText | None = None
    email: EmailStr | None = None
    phone: Phone | None = None
    website: AnyHttpUrl | None = None
    address: Address | None = None
    city: City | None = None
    postal_code: PostalCode | None = None
    country: Country | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    timezone: str | None = None
    amenities: list[Amenity] | None = PydField(default=None, max_length=len(Amenity))
    cancellation_hours: CancellationHours | None = None
    allow_on_site_payment: bool | None = None
    allow_online_payment: bool | None = None
    is_active: bool | None = None
    # Closing a venue with bookings ahead: the owner confirms they are cancelled (and refunded).
    cancel_upcoming_bookings: bool = False
    cancellation_reason: ClosureReason | None = None


class CompanySummaryOut(ResponseModel):
    id: uuid.UUID
    name: str
    city: str
    address: str
    logo_url: str | None
    cover_url: str | None
    rating_avg: float
    rating_count: int
    sports: list[Sport] = PydField(description="Each sport once, the main sport (most fields) first")
    min_price_cents: int | None
    currency: str
    latitude: float | None
    longitude: float | None
    distance_km: float | None = None
    is_favorite: bool = False
    # The venue's biggest running deal, for the "Deal" badge on its card.
    deal: DealOut | None = None
    # Only in the "Recommended" order: why this venue is suggested to this person.
    recommendation: RecommendationOut | None = None


class CompanyContactOut(ResponseModel):
    phone: str
    email: str | None
    website: str | None


class CompanyDetailOut(CompanySummaryOut):
    description: str | None
    postal_code: str | None
    country: str
    timezone: str
    amenities: list[Amenity]
    contact: CompanyContactOut
    cancellation_hours: int
    allow_on_site_payment: bool
    online_payment_available: bool
    fields: list[FieldOut]
    deals: list[DealOut] = PydField(default_factory=list)  # running automatic deals (players' view)


class OwnerCompanyOut(CompanyDetailOut):
    is_active: bool
    allow_online_payment: bool
    stripe_account_connected: bool
    stripe_charges_enabled: bool
    # Suspended by SportSpot: hidden from players until reinstated; the owner can't show it meanwhile.
    is_suspended: bool = False
    suspension_reason: str | None = None
