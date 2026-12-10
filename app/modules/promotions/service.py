"""Promotions: the owner's side (create, change, pause, end) and the price a player pays.

The price of a booking is always worked out here, on the server, from the field's own slot prices
and the venue's promotions. Nothing the app sends can lower it: the app only names the slots and,
optionally, a code, and gets back what the server decided.
"""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.time import utcnow
from app.modules.availability.engine import Slot
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.companies.models import Company
from app.modules.fields.models import Field
from app.modules.promotions.models import DiscountType, Promotion, PromotionKind
from app.modules.promotions.rules import (
    PricedSlot,
    PromotionState,
    best,
    booking_discount,
    covers,
    slot_discount,
    state,
)
from app.modules.promotions.schemas import (
    AppliedPromotionOut,
    CodeStatus,
    DealOut,
    PromotionIn,
    PromotionOut,
    normalize_code,
)
from app.modules.users.models import User, UserRole

MAX_OPEN_PROMOTIONS = 30  # not ended, per venue
MAX_PROMOTIONS = 300  # all time, per venue


class PromoCodeRejected(ValidationFailed):
    """A code that can't be used for this booking. Counted by the wrong-code limiter."""


# --- Counting uses -------------------------------------------------------------------------------


def counts_as_use(now: datetime) -> ColumnElement[bool]:
    """A booking holds its promotion while it's confirmed or its payment is still in progress."""
    return or_(
        Booking.status == BookingStatus.CONFIRMED,
        and_(Booking.status == BookingStatus.PENDING_PAYMENT, Booking.hold_expires_at > now),
    )


async def uses_of(session: AsyncSession, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, int]:
    ids = list(ids)
    if not ids:
        return {}
    rows = await session.execute(
        select(Booking.promotion_id, func.count())
        .where(Booking.promotion_id.in_(ids), counts_as_use(utcnow()))
        .group_by(Booking.promotion_id)
    )
    return {pid: int(n) for pid, n in rows.all() if pid is not None}


def local_today(company: Company) -> date:
    return datetime.now(ZoneInfo(company.timezone)).date()


# --- Owner side ----------------------------------------------------------------------------------


async def _check_fields(session: AsyncSession, company: Company, field_ids: list[uuid.UUID] | None) -> None:
    if not field_ids:
        return
    found = set(
        (await session.scalars(select(Field.id).where(Field.company_id == company.id, Field.id.in_(field_ids)))).all()
    )
    if found != set(field_ids):
        raise ValidationFailed("Some of these fields aren't part of this venue", code="invalid_fields")


def _values(data: PromotionIn) -> dict[str, object]:
    return data.model_dump()


async def create_promotion(session: AsyncSession, company: Company, data: PromotionIn) -> PromotionOut:
    if data.starts_on < local_today(company):
        raise ValidationFailed("The start date is in the past", code="date_in_past")
    await _check_fields(session, company, data.field_ids)
    counts = (
        await session.execute(
            select(func.count(), func.count().filter(Promotion.ended_at.is_(None))).where(
                Promotion.company_id == company.id
            )
        )
    ).one()
    if counts[0] >= MAX_PROMOTIONS or counts[1] >= MAX_OPEN_PROMOTIONS:
        raise ValidationFailed("End some of your promotions before adding more", code="limit_reached")
    promo = Promotion(company_id=company.id, **_values(data))
    await _save(session, promo)
    return (await promotions_out(session, company, [promo]))[0]


async def _save(session: AsyncSession, promo: Promotion) -> None:
    try:
        async with session.begin_nested():
            session.add(promo)
            await session.flush()
    except IntegrityError as exc:
        if "uq_promotions_live_code" in str(exc.orig):
            raise Conflict("You already have a running promotion with this code", code="code_taken") from exc
        raise


async def get_owned_promotion(
    session: AsyncSession, owner: User, promotion_id: uuid.UUID, *, lock: bool = False
) -> tuple[Promotion, Company]:
    stmt: Select[Promotion, Company] = (
        select(Promotion, Company).join(Company, Company.id == Promotion.company_id).where(Promotion.id == promotion_id)
    )
    if owner.role != UserRole.ADMIN:
        stmt = stmt.where(Company.owner_id == owner.id)
    if lock:
        stmt = stmt.with_for_update(of=Promotion)
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise NotFound("Promotion not found")  # also someone else's: never confirm it exists
    return row[0], row[1]


async def update_promotion(
    session: AsyncSession, owner: User, promotion_id: uuid.UUID, data: PromotionIn
) -> PromotionOut:
    """Change a promotion. Bookings already made keep the price they were made with."""
    promo, company = await get_owned_promotion(session, owner, promotion_id, lock=True)
    if promo.ended_at is not None:
        raise Conflict("This promotion has ended", code="promotion_ended")
    if data.kind != promo.kind:
        raise ValidationFailed("A deal can't become a code or the other way round", code="kind_change")
    used = (await uses_of(session, [promo.id])).get(promo.id, 0) or await _ever_used(session, promo.id)
    if used and data.code != promo.code:
        raise Conflict("People already used this code. End it and create a new one instead.", code="code_in_use")
    if data.starts_on != promo.starts_on and data.starts_on < min(promo.starts_on, local_today(company)):
        raise ValidationFailed("The start date is in the past", code="date_in_past")
    await _check_fields(session, company, data.field_ids)
    for key, value in _values(data).items():
        setattr(promo, key, value)
    await _save(session, promo)
    return (await promotions_out(session, company, [promo]))[0]


async def _ever_used(session: AsyncSession, promotion_id: uuid.UUID) -> int:
    return int(await session.scalar(select(func.count()).where(Booking.promotion_id == promotion_id)) or 0)


async def set_paused(session: AsyncSession, owner: User, promotion_id: uuid.UUID, paused: bool) -> PromotionOut:
    promo, company = await get_owned_promotion(session, owner, promotion_id, lock=True)
    if promo.ended_at is not None:
        raise Conflict("This promotion has ended", code="promotion_ended")
    promo.is_paused = paused
    await session.flush()
    return (await promotions_out(session, company, [promo]))[0]


async def end_promotion(session: AsyncSession, owner: User, promotion_id: uuid.UUID) -> PromotionOut:
    """End it for good. Bookings made with it keep their price."""
    promo, company = await get_owned_promotion(session, owner, promotion_id, lock=True)
    if promo.ended_at is None:
        promo.ended_at = utcnow()
        await session.flush()
    return (await promotions_out(session, company, [promo]))[0]


async def delete_promotion(session: AsyncSession, owner: User, promotion_id: uuid.UUID) -> None:
    """Only a promotion nobody used: one with bookings is ended instead, so its results stay."""
    promo, _ = await get_owned_promotion(session, owner, promotion_id, lock=True)
    if await _ever_used(session, promo.id):
        raise Conflict("Bookings were made with this promotion. End it instead.", code="promotion_used")
    await session.delete(promo)


async def list_promotions(session: AsyncSession, company: Company) -> list[PromotionOut]:
    promos = (
        await session.scalars(
            select(Promotion)
            .where(Promotion.company_id == company.id)
            .order_by(Promotion.ended_at.is_not(None), Promotion.starts_on.desc(), Promotion.created_at.desc())
        )
    ).all()
    return await promotions_out(session, company, promos)


async def promotions_out(session: AsyncSession, company: Company, promos: Sequence[Promotion]) -> list[PromotionOut]:
    ids = [p.id for p in promos]
    uses = await uses_of(session, ids)
    totals: dict[uuid.UUID, tuple[int, int]] = {}
    if ids:
        from app.modules.insights.service import earns

        rows = (
            await session.execute(
                select(
                    Booking.promotion_id,
                    Booking.status,
                    Booking.no_show,
                    Booking.payment_status,
                    Booking.price_cents,
                    Booking.discount_cents,
                ).where(Booking.promotion_id.in_(ids), Booking.status == BookingStatus.CONFIRMED)
            )
        ).all()
        for row in rows:
            discount, revenue = totals.get(row.promotion_id, (0, 0))
            totals[row.promotion_id] = (
                discount + row.discount_cents,
                revenue + (row.price_cents if earns(row) else 0),
            )
    today = local_today(company)
    return [
        PromotionOut(
            id=p.id,
            company_id=p.company_id,
            kind=p.kind,
            name=p.name,
            code=p.code,
            discount_type=p.discount_type,
            discount_value=p.discount_value,
            starts_on=p.starts_on,
            ends_on=p.ends_on,
            weekdays=p.weekdays,
            start_time=p.start_time,
            end_time=p.end_time,
            field_ids=p.field_ids,
            max_uses=p.max_uses,
            once_per_player=p.once_per_player,
            new_customers_only=p.new_customers_only,
            min_minutes=p.min_minutes,
            state=state(p, today, uses.get(p.id, 0)),
            uses=uses.get(p.id, 0),
            discount_given_cents=totals.get(p.id, (0, 0))[0],
            revenue_cents=totals.get(p.id, (0, 0))[1],
            ended_at=p.ended_at,
            created_at=p.created_at or utcnow(),
        )
        for p in promos
    ]


# --- Live deals ----------------------------------------------------------------------------------


def _open(today: date) -> ColumnElement[bool]:
    """Not paused or ended, and the dates are still ahead or running (by the given local day)."""
    return and_(
        Promotion.is_paused.is_(False),
        Promotion.ended_at.is_(None),
        or_(Promotion.ends_on.is_(None), Promotion.ends_on >= today),
    )


async def live_deals(session: AsyncSession, company: Company, *, lock: bool = False) -> list[Promotion]:
    """Deals that can still lower a price, oldest first: running ones, and ones starting later
    (they apply to slots on their dates, whenever the booking is made). Used-up ones are left out."""
    today = local_today(company)
    stmt = select(Promotion).where(
        Promotion.company_id == company.id, Promotion.kind == PromotionKind.DEAL, _open(today)
    )
    stmt = stmt.order_by(Promotion.created_at, Promotion.id)
    if lock:
        stmt = stmt.with_for_update()
    deals = list((await session.scalars(stmt)).all())
    uses = await uses_of(session, [d.id for d in deals if d.max_uses is not None])
    return [d for d in deals if d.max_uses is None or uses.get(d.id, 0) < d.max_uses]


async def public_deals(session: AsyncSession, companies: Sequence[Company]) -> dict[uuid.UUID, list[DealOut]]:
    """Running deals of several venues (for cards and the venue page), in one query."""
    if not companies:
        return {}
    by_id = {c.id: c for c in companies}
    earliest = min(local_today(c) for c in companies) - timedelta(days=1)
    rows = (
        await session.scalars(
            select(Promotion)
            .where(
                Promotion.company_id.in_(by_id),
                Promotion.kind == PromotionKind.DEAL,
                _open(earliest),
                Promotion.starts_on <= earliest + timedelta(days=2),
            )
            .order_by(Promotion.created_at)
        )
    ).all()
    uses = await uses_of(session, [p.id for p in rows if p.max_uses is not None])
    result: dict[uuid.UUID, list[DealOut]] = {}
    for p in rows:
        if state(p, local_today(by_id[p.company_id]), uses.get(p.id, 0)) == PromotionState.RUNNING:
            result.setdefault(p.company_id, []).append(DealOut.model_validate(p))
    return result


def headline(deals: Sequence[DealOut]) -> DealOut | None:
    """The deal a venue card shows: the biggest percentage, else the biggest amount."""
    if not deals:
        return None
    return max(deals, key=lambda d: (d.discount_type == DiscountType.PERCENT, d.discount_value))


def live_deal_exists(today_expr: ColumnElement[date]) -> ColumnElement[bool]:
    """SQL: the venue (Company) has a running deal that isn't used up. For "Deals near you"."""
    uses = (
        select(func.count())
        .where(Booking.promotion_id == Promotion.id, counts_as_use(utcnow()))
        .correlate(Promotion)
        .scalar_subquery()
    )
    return (
        select(Promotion.id)
        .where(
            Promotion.company_id == Company.id,
            Promotion.kind == PromotionKind.DEAL,
            Promotion.is_paused.is_(False),
            Promotion.ended_at.is_(None),
            Promotion.starts_on <= today_expr,
            or_(Promotion.ends_on.is_(None), Promotion.ends_on >= today_expr),
            or_(Promotion.max_uses.is_(None), uses < Promotion.max_uses),
        )
        .correlate(Company)
        .exists()
    )


# --- Who may use it ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Shopper:
    """What the rules need to know about the person booking."""

    user_id: uuid.UUID | None
    used: frozenset[uuid.UUID]  # promotions they hold a booking with
    is_customer: bool  # booked at this venue before


async def shopper(session: AsyncSession, company: Company, user: User | None) -> Shopper:
    if user is None:
        return Shopper(user_id=None, used=frozenset(), is_customer=False)
    now = utcnow()
    used = (
        await session.scalars(
            select(Booking.promotion_id)
            .where(Booking.user_id == user.id, Booking.promotion_id.is_not(None), counts_as_use(now))
            .distinct()
        )
    ).all()
    booked_before = await session.scalar(
        select(Booking.id)
        .where(Booking.user_id == user.id, Booking.company_id == company.id, counts_as_use(now))
        .limit(1)
    )
    return Shopper(
        user_id=user.id, used=frozenset(u for u in used if u is not None), is_customer=booked_before is not None
    )


def _personal_block(promo: Promotion, who: Shopper) -> str | None:
    if promo.once_per_player and promo.id in who.used:
        return "code_already_used"
    if promo.new_customers_only and who.is_customer:
        return "code_new_customers_only"
    return None


# --- Prices --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Price:
    list_price_cents: int
    discount_cents: int
    promotion: Promotion | None
    code_status: CodeStatus | None

    @property
    def price_cents(self) -> int:
        return self.list_price_cents - self.discount_cents

    def applied(self) -> AppliedPromotionOut | None:
        p = self.promotion
        if p is None:
            return None
        return AppliedPromotionOut(
            id=p.id,
            kind=p.kind,
            name=p.name,
            code=p.code,
            discount_type=p.discount_type,
            discount_value=p.discount_value,
        )


_CODE_MESSAGES = {
    "code_invalid": "This code doesn't exist at this venue",
    "code_not_started": "This code isn't valid yet",
    "code_expired": "This code has expired",
    "code_paused": "This code isn't active right now",
    "code_used_up": "This code has been fully used",
    "code_already_used": "You've already used this code",
    "code_new_customers_only": "This code is only for a first booking at this venue",
    "code_not_valid_here": "This code isn't valid for this field or time",
    "code_min_minutes": "This code needs a longer booking",
}


def _reject(code: str, **details: object) -> PromoCodeRejected:
    return PromoCodeRejected(_CODE_MESSAGES[code], code=code, details=details or None)


async def _find_code(session: AsyncSession, company: Company, typed: str, *, lock: bool) -> Promotion:
    code = normalize_code(typed)
    if not 3 <= len(code) <= 20:
        raise _reject("code_invalid")
    stmt = select(Promotion).where(
        Promotion.company_id == company.id,
        Promotion.kind == PromotionKind.CODE,
        Promotion.code == code,
        Promotion.ended_at.is_(None),
    )
    if lock:
        stmt = stmt.with_for_update()
    promo = await session.scalar(stmt)
    if promo is None:
        raise _reject("code_invalid")
    return promo


async def price_booking(
    session: AsyncSession,
    *,
    company: Company,
    field: Field,
    chain: Sequence[Slot],
    user: User | None,
    code: str | None,
    lock: bool,
) -> Price:
    """What these slots cost this person, with the best promotion they can have.

    With lock=True (when actually booking) the promotions are locked first, so two people can't
    both take the last use of "the first 50 bookings".
    """
    tz = ZoneInfo(company.timezone)
    slots = [PricedSlot(s.start, s.end, s.price_cents) for s in chain]
    list_price = sum(s.price_cents for s in slots)
    who = await shopper(session, company, user)

    deals = await live_deals(session, company, lock=lock)
    offers = [(d, booking_discount(d, field.id, slots, tz)) for d in deals if _personal_block(d, who) is None]
    chosen = best(offers)

    code_status: CodeStatus | None = None
    if code:
        promo = await _find_code(session, company, code, lock=lock)
        today = local_today(company)
        uses = (await uses_of(session, [promo.id])).get(promo.id, 0)
        match state(promo, today, uses):
            case PromotionState.ENDED:
                raise _reject("code_expired")
            case PromotionState.PAUSED:
                raise _reject("code_paused")
            case PromotionState.USED_UP:
                raise _reject("code_used_up")
            case PromotionState.SCHEDULED:
                if not any(covers(promo, field.id, s.start.astimezone(tz)) for s in slots):
                    raise _reject("code_not_started", starts_on=promo.starts_on.isoformat())
        blocked = _personal_block(promo, who)
        if blocked:
            raise _reject(blocked)
        minutes = (slots[-1].end - slots[0].start).total_seconds() / 60
        if promo.min_minutes and minutes < promo.min_minutes:
            raise _reject("code_min_minutes", min_minutes=promo.min_minutes)
        discount = booking_discount(promo, field.id, slots, tz)
        if discount <= 0:
            if list_price == 0:
                raise _reject("code_not_valid_here")
            starts_later = promo.starts_on > slots[0].start.astimezone(tz).date()
            raise _reject("code_not_started" if starts_later else "code_not_valid_here")
        if chosen is None or discount >= chosen[1]:
            chosen, code_status = (promo, discount), CodeStatus.APPLIED
        else:
            code_status = CodeStatus.BETTER_DEAL

    if chosen is None:
        return Price(list_price_cents=list_price, discount_cents=0, promotion=None, code_status=code_status)
    promo_chosen, discount = chosen
    return Price(
        list_price_cents=list_price,
        discount_cents=min(discount, list_price),
        promotion=promo_chosen,  # type: ignore[arg-type]
        code_status=code_status,
    )


@dataclass(frozen=True, slots=True)
class SlotDeal:
    price_cents: int  # with the deal
    original_price_cents: int


async def slot_deals(
    session: AsyncSession, company: Company, field: Field, slots: Sequence[Slot], user: User | None
) -> tuple[dict[datetime, SlotDeal], int | None]:
    """Deal prices for a day's slots (crossed-out prices in the slot picker), and the shortest
    booking length that unlocks a deal needing a minimum the single slots don't reach."""
    deals = await live_deals(session, company)
    if not deals or not slots:
        return {}, None
    who = await shopper(session, company, user)
    deals = [d for d in deals if _personal_block(d, who) is None]
    tz = ZoneInfo(company.timezone)
    result: dict[datetime, SlotDeal] = {}
    longer: int | None = None
    for slot in slots:
        local = slot.start.astimezone(tz)
        length = (slot.end - slot.start).total_seconds() / 60
        saving = 0
        for deal in deals:
            if not covers(deal, field.id, local):
                continue
            if deal.min_minutes and length < deal.min_minutes:
                longer = min(longer or deal.min_minutes, deal.min_minutes)
                continue
            saving = max(saving, slot_discount(deal, slot.price_cents))
        if saving > 0:
            result[slot.start] = SlotDeal(price_cents=slot.price_cents - saving, original_price_cents=slot.price_cents)
    return result, longer


def currency() -> str:
    return get_settings().currency
