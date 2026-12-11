import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from enum import StrEnum
from typing import Any

from sqlalchemy import Select, and_, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.errors import Forbidden, NotFound, ValidationFailed
from app.core.schemas import Page, PageParams
from app.modules.availability.models import AvailabilityRule
from app.modules.companies.geo import distance_km, within_radius
from app.modules.companies.models import Company
from app.modules.companies.schemas import (
    CompanyContactOut,
    CompanyCreate,
    CompanyDetailOut,
    CompanySummaryOut,
    CompanyUpdate,
    OwnerCompanyOut,
)
from app.modules.favorites.models import Favorite
from app.modules.fields.models import Field, Sport
from app.modules.fields.service import field_out
from app.modules.media.storage import delete_image, media_url
from app.modules.promotions.service import headline, live_deal_exists, public_deals
from app.modules.recommendations.activity import record_view
from app.modules.recommendations.profile import build_profile
from app.modules.recommendations.ranking import Origin, Ranking
from app.modules.users.models import User


class CompanySort(StrEnum):
    RECOMMENDED = "recommended"
    RATING = "rating"
    DISTANCE = "distance"
    PRICE = "price"
    NAME = "name"


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def search_companies(
    session: AsyncSession,
    *,
    page: PageParams,
    user: User | None,
    query: str | None = None,
    city: str | None = None,
    sport: Sport | None = None,
    lat: float | None = None,
    lng: float | None = None,
    radius_km: float | None = None,
    min_rating: float | None = None,
    sort: CompanySort = CompanySort.RECOMMENDED,
    favorites_only: bool = False,
    deals_only: bool = False,
) -> Page[CompanySummaryOut]:
    # "From" price: the cheapest slot players can book, so off-peak prices in the opening hours count.
    rule_prices = (
        select(AvailabilityRule.field_id, func.min(AvailabilityRule.price_cents).label("min_rule_price"))
        .where(
            AvailabilityRule.is_active.is_(True),
            AvailabilityRule.price_cents.is_not(None),
            or_(AvailabilityRule.valid_until.is_(None), AvailabilityRule.valid_until >= func.current_date()),
        )
        .group_by(AvailabilityRule.field_id)
        .subquery()
    )
    fields_agg = (
        select(
            Field.company_id.label("company_id"),
            func.array_agg(Field.sport).label("sports"),  # one per field: ordered by use below
            func.min(
                func.least(Field.base_price_cents, func.coalesce(rule_prices.c.min_rule_price, Field.base_price_cents))
            ).label("min_price"),
        )
        .outerjoin(rule_prices, rule_prices.c.field_id == Field.id)
        .where(Field.is_active.is_(True))
        .group_by(Field.company_id)
    )
    if sport is not None:
        fields_agg = fields_agg.having(func.bool_or(Field.sport == sport))
    agg = fields_agg.subquery()

    has_location = lat is not None and lng is not None
    distance = distance_km(lat, lng).label("distance_km") if has_location else literal(None).label("distance_km")  # type: ignore[arg-type]

    stmt: Select[Any] = (
        select(Company, agg.c.sports, agg.c.min_price, distance)
        .join(agg, agg.c.company_id == Company.id)
        .where(Company.is_active.is_(True))
    )
    if favorites_only:
        if user is None:
            return Page(items=[], total=0, page=page.page, page_size=page.page_size)
        stmt = stmt.join(Favorite, (Favorite.company_id == Company.id) & (Favorite.user_id == user.id))
    if query:
        pattern = f"%{_escape_like(query)}%"
        stmt = stmt.where(
            Company.name.ilike(pattern, escape="\\")
            | Company.city.ilike(pattern, escape="\\")
            | Company.address.ilike(pattern, escape="\\")
        )
    if city:
        stmt = stmt.where(func.lower(Company.city) == city.lower())
    if min_rating is not None:
        stmt = stmt.where(Company.rating_avg >= min_rating)
    if deals_only:
        stmt = stmt.where(live_deal_exists(func.date(func.timezone(Company.timezone, func.now()))))
    if has_location and radius_km is not None:
        stmt = stmt.where(within_radius(lat, lng, radius_km))  # type: ignore[arg-type]

    total = await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0

    ranking: Ranking | None = None
    if sort == CompanySort.DISTANCE and has_location:
        order = [distance.asc().nulls_last()]
    elif sort == CompanySort.RATING:
        order = [Company.rating_avg.desc(), Company.rating_count.desc()]
    elif sort == CompanySort.PRICE:
        order = [agg.c.min_price.asc()]
    elif sort == CompanySort.NAME:
        order = [Company.name.asc()]
    else:
        profile = await build_profile(session, user)
        origin: Origin | None = None
        proximity_distance: Any = distance
        if has_location:
            origin = Origin(lat, lng, live=True)  # type: ignore[arg-type]
        elif profile.home is not None:
            origin = Origin(*profile.home, live=False)
            proximity_distance = distance_km(*profile.home)
        ranking = Ranking(profile, origin)
        stmt, score = ranking.apply(stmt, sports=agg.c.sports, min_price=agg.c.min_price, distance=proximity_distance)
        order = [score.desc(), Company.rating_count.desc()]
    stmt = stmt.order_by(*order, Company.id).offset(page.offset).limit(page.page_size)

    rows = (await session.execute(stmt)).all()
    favorite_ids = await _favorite_ids(session, user, [row[0].id for row in rows])
    deals = await public_deals(session, [row[0] for row in rows])
    items: list[CompanySummaryOut] = []
    for row in rows:
        company, sports, min_price, dist = row[:4]
        item = _summary(company, sports, min_price, dist, company.id in favorite_ids)
        item.deal = headline(deals.get(company.id, []))
        if ranking is not None:
            factors = {
                key.removeprefix("rec_"): float(value) for key, value in row._mapping.items() if key.startswith("rec_")
            }
            item.recommendation = ranking.reason(company, item.sports, factors, sport_filter=sport)
        items.append(item)
    return Page(items=items, total=total, page=page.page, page_size=page.page_size)


async def get_public_company(session: AsyncSession, company_id: uuid.UUID, user: User | None) -> CompanyDetailOut:
    company = await session.scalar(
        select(Company)
        .where(Company.id == company_id, Company.is_active.is_(True))
        .options(selectinload(Company.fields))
    )
    if company is None:
        raise NotFound("Company not found")
    if user is not None and user.id != company.owner_id:
        await record_view(session, user, company.id)
    favorites = await _favorite_ids(session, user, [company.id])
    detail = _detail(company, CompanyDetailOut, active_fields_only=True, is_favorite=company.id in favorites)
    detail.deals = (await public_deals(session, [company])).get(company.id, [])
    detail.deal = headline(detail.deals)
    return detail


# --- Owner side --------------------------------------------------------------------------------


async def get_owned_company(
    session: AsyncSession, company_id: uuid.UUID, owner: User, *, for_update: bool = False
) -> Company:
    """Load a company the user manages. Returns 404 (not 403) so ids of others' companies can't be probed."""
    stmt = select(Company).where(Company.id == company_id)
    stmt = stmt.where(Company.owner_id == owner.id)
    if for_update:
        stmt = stmt.with_for_update()
    company = await session.scalar(stmt)
    if company is None:
        raise NotFound("Company not found")
    return company


async def list_owned_companies(session: AsyncSession, owner: User) -> list[OwnerCompanyOut]:
    companies = (
        await session.scalars(
            select(Company)
            .where(Company.owner_id == owner.id)
            .options(selectinload(Company.fields))
            .order_by(Company.created_at)
        )
    ).all()
    return [_detail(c, OwnerCompanyOut, active_fields_only=False) for c in companies]


async def get_owner_company(session: AsyncSession, company_id: uuid.UUID, owner: User) -> OwnerCompanyOut:
    company = await get_owned_company(session, company_id, owner)
    await session.refresh(company, ["fields"])
    return _detail(company, OwnerCompanyOut, active_fields_only=False)


MAX_COMPANIES_PER_OWNER = 20
_CLEARABLE_FIELDS = {"description", "email", "website", "postal_code", "latitude", "longitude"}


async def create_company(session: AsyncSession, owner: User, data: CompanyCreate) -> OwnerCompanyOut:
    count = await session.scalar(select(func.count()).where(Company.owner_id == owner.id)) or 0
    if count >= MAX_COMPANIES_PER_OWNER:
        raise ValidationFailed("You have reached the maximum number of companies", code="limit_reached")
    if not (data.allow_on_site_payment or data.allow_online_payment):
        raise ValidationFailed("Keep at least one way to pay", code="no_payment_method")
    values = data.model_dump()
    values["website"] = str(data.website) if data.website else None
    company = Company(owner_id=owner.id, **values)
    company.fields = []
    session.add(company)
    await session.flush()
    return _detail(company, OwnerCompanyOut, active_fields_only=False)


async def update_company(
    session: AsyncSession, company_id: uuid.UUID, owner: User, data: CompanyUpdate
) -> OwnerCompanyOut:
    company = await get_owned_company(session, company_id, owner, for_update=True)
    changes = data.model_dump(exclude_unset=True, exclude=_CLOSURE_OPTIONS)
    if changes.get("is_active") is True and company.is_suspended:
        raise Forbidden(
            "SportSpot suspended this venue, so it can't be shown to players. "
            "Reply to our email if you have questions.",
            code="venue_suspended",
        )
    closing = changes.get("is_active") is False and company.is_active
    if "website" in changes:
        changes["website"] = str(data.website) if data.website else None
    for key, value in changes.items():
        if value is None and key not in _CLEARABLE_FIELDS:
            raise ValidationFailed(f"'{key}' cannot be empty", code="required_field")
        setattr(company, key, value)
    if (company.latitude is None) != (company.longitude is None):
        raise ValidationFailed("Latitude and longitude must be set together", code="invalid_location")
    if not (company.allow_on_site_payment or company.allow_online_payment):
        raise ValidationFailed("Keep at least one way to pay", code="no_payment_method")
    if closing:  # last: every other check has passed before any booking is cancelled and refunded
        await _close(session, company, data)
    await session.flush()
    await session.refresh(company, ["fields"])
    return _detail(company, OwnerCompanyOut, active_fields_only=False)


_CLOSURE_OPTIONS = {"cancel_upcoming_bookings", "cancellation_reason"}


async def _close(session: AsyncSession, company: Company, data: CompanyUpdate) -> None:
    """Taking the venue off the app. Its fields are locked first so no booking slips in meanwhile."""
    from app.modules.bookings.service import release_for_closure  # bookings depends on companies

    await session.execute(select(Field.id).where(Field.company_id == company.id).with_for_update())
    await release_for_closure(
        session,
        company_id=company.id,
        cancel=data.cancel_upcoming_bookings,
        reason=data.cancellation_reason or "The venue is closed on the app",
    )


async def set_company_image(
    session: AsyncSession, company_id: uuid.UUID, owner: User, kind: str, path: str
) -> OwnerCompanyOut:
    company = await get_owned_company(session, company_id, owner, for_update=True)
    attr = "logo_path" if kind == "logo" else "cover_path"
    old = getattr(company, attr)
    setattr(company, attr, path)
    await session.flush()
    await delete_image(old)
    await session.refresh(company, ["fields"])
    return _detail(company, OwnerCompanyOut, active_fields_only=False)


# --- Mapping -----------------------------------------------------------------------------------


async def _favorite_ids(session: AsyncSession, user: User | None, ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    if user is None or not ids:
        return set()
    rows = await session.scalars(
        select(Favorite.company_id).where(and_(Favorite.user_id == user.id, Favorite.company_id.in_(ids)))
    )
    return set(rows.all())


def sports_by_use(sports: Iterable[Sport]) -> list[Sport]:
    """Each sport once, the venue's main sport (most fields) first; ties in the usual sport order."""
    counts = Counter(sports)
    order = list(Sport)
    return sorted(counts, key=lambda sport: (-counts[sport], order.index(sport)))


def _summary(
    company: Company, sports: list[str] | None, min_price: int | None, distance: float | None, is_favorite: bool
) -> CompanySummaryOut:
    return CompanySummaryOut(
        id=company.id,
        name=company.name,
        city=company.city,
        address=company.address,
        logo_url=media_url(company.logo_path),
        cover_url=media_url(company.cover_path),
        rating_avg=float(company.rating_avg),
        rating_count=company.rating_count,
        sports=sports_by_use(Sport(s) for s in (sports or [])),
        min_price_cents=min_price,
        currency=get_settings().currency,
        latitude=company.latitude,
        longitude=company.longitude,
        distance_km=round(distance, 2) if distance is not None else None,
        is_favorite=is_favorite,
    )


def _detail[T: CompanyDetailOut](
    company: Company, model: type[T], *, active_fields_only: bool, is_favorite: bool = False
) -> T:
    fields = sorted(
        (f for f in company.fields if f.is_active or not active_fields_only), key=lambda f: (f.sort_order, f.name)
    )
    active = [f for f in fields if f.is_active]
    data: dict[str, Any] = {
        **_summary(
            company,
            [f.sport for f in active],
            min((f.base_price_cents for f in active), default=None),
            None,
            is_favorite,
        ).model_dump(),
        "sports": sports_by_use(f.sport for f in active),
        "description": company.description,
        "postal_code": company.postal_code,
        "country": company.country,
        "timezone": company.timezone,
        "amenities": company.amenities or [],
        "contact": CompanyContactOut(phone=company.phone, email=company.email, website=company.website),
        "cancellation_hours": company.cancellation_hours,
        "allow_on_site_payment": company.allow_on_site_payment,
        "online_payment_available": company.online_payments_ready,
        "fields": [field_out(f) for f in fields],
    }
    if issubclass(model, OwnerCompanyOut):
        data |= {
            "is_active": company.is_active,
            "allow_online_payment": company.allow_online_payment,
            "stripe_account_connected": company.stripe_account_id is not None,
            "stripe_charges_enabled": company.stripe_charges_enabled,
            "is_suspended": company.is_suspended,
            "suspension_reason": company.suspension_reason,
        }
    return model.model_validate(data)
