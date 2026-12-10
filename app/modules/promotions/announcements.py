"""Telling nearby players about a new deal: once per deal, and never pushy.

Who hears about it: people who booked a field of the deal's sport in the app in the last six months
at a venue within 15 km, and people who saved the venue as a favourite. Not the owner, and for a
deal meant for new customers not the people who already booked there.

Limits: one notification per deal, and per player at most one about the same venue in 7 days. It's
a low-priority push in its own "Deals" category, so it only arrives in the daytime, counts against
the daily cap, and people can turn it off. Codes are never announced: the venue shares those itself.
"""

import logging
import uuid
from collections.abc import Sequence
from datetime import time, timedelta

from sqlalchemy import select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import SessionFactory
from app.core.time import utcnow
from app.modules.bookings.models import Booking, BookingSource, BookingStatus
from app.modules.companies.geo import within_radius
from app.modules.companies.models import Company
from app.modules.favorites.models import Favorite
from app.modules.fields.models import Field
from app.modules.notifications.catalog import NotificationType as T
from app.modules.notifications.models import Notification
from app.modules.notifications.service import notify
from app.modules.promotions.models import DiscountType, Promotion, PromotionKind
from app.modules.promotions.rules import PromotionState, state
from app.modules.promotions.service import local_today, uses_of

logger = logging.getLogger(__name__)

RADIUS_KM = 15.0
PLAYED_WITHIN = timedelta(days=180)
SAME_VENUE_GAP = timedelta(days=7)
MAX_RECIPIENTS = 1000
_BATCH = 20

_DAYS_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_DAYS_EL = ["Δευ", "Τρι", "Τετ", "Πεμ", "Παρ", "Σαβ", "Κυρ"]


def describe_days(weekdays: Sequence[int] | None, names: list[str]) -> str:
    """ "Mon–Fri", "Sat, Sun", "Mon, Wed–Fri"; empty for every day."""
    if not weekdays or len(set(weekdays)) == 7:
        return ""
    days = sorted(set(weekdays))
    runs: list[list[int]] = []
    for d in days:
        if runs and d == runs[-1][-1] + 1:
            runs[-1].append(d)
        else:
            runs.append([d])
    parts = [
        names[r[0] - 1]
        if len(r) == 1
        else f"{names[r[0] - 1]}–{names[r[-1] - 1]}"
        if len(r) > 2
        else f"{names[r[0] - 1]}, {names[r[1] - 1]}"
        for r in runs
    ]
    return ", ".join(parts)


def _clock(t: time | None) -> str:
    return "24:00" if t == time(0) else f"{t:%H:%M}" if t else ""


def describe_when(promo: Promotion, names: list[str]) -> str:
    days = describe_days(promo.weekdays, names)
    hours = f"{_clock(promo.start_time)}–{_clock(promo.end_time)}" if promo.start_time else ""
    return " ".join(p for p in (days, hours) if p)


async def _sports(session: AsyncSession, company: Company, promo: Promotion) -> list[str]:
    stmt = select(Field.sport).where(Field.company_id == company.id, Field.is_active.is_(True)).distinct()
    if promo.field_ids:
        stmt = stmt.where(Field.id.in_(promo.field_ids))
    return [str(s) for s in (await session.scalars(stmt)).all()]


async def recipients(session: AsyncSession, company: Company, promo: Promotion) -> list[uuid.UUID]:
    sports = await _sports(session, company, promo)
    if not sports:
        return []
    now = utcnow()
    candidates = []
    if company.latitude is not None and company.longitude is not None:
        candidates.append(
            select(Booking.user_id.label("user_id"))
            .join(Field, Field.id == Booking.field_id)
            .join(Company, Company.id == Booking.company_id)
            .where(
                Booking.user_id.is_not(None),
                Booking.source == BookingSource.APP,
                Booking.status == BookingStatus.CONFIRMED,
                Booking.start_at > now - PLAYED_WITHIN,
                Field.sport.in_(sports),
                Company.is_active.is_(True),
                within_radius(company.latitude, company.longitude, RADIUS_KM),
            )
        )
    candidates.append(select(Favorite.user_id.label("user_id")).where(Favorite.company_id == company.id))
    people = union(*candidates).subquery()
    stmt = select(people.c.user_id).where(people.c.user_id != company.owner_id)
    recent = select(Notification.user_id).where(
        Notification.type == T.DEAL_NEARBY.value,
        Notification.data["company_id"].astext == str(company.id),
        Notification.created_at > now - SAME_VENUE_GAP,
    )
    stmt = stmt.where(people.c.user_id.not_in(recent))
    if promo.new_customers_only:
        customers = select(Booking.user_id).where(
            Booking.company_id == company.id, Booking.status == BookingStatus.CONFIRMED, Booking.user_id.is_not(None)
        )
        stmt = stmt.where(people.c.user_id.not_in(customers))
    return [u for u in (await session.scalars(stmt.limit(MAX_RECIPIENTS))).all() if u is not None]


async def announce(session: AsyncSession, company: Company, promo: Promotion) -> int:
    users = await recipients(session, company, promo)
    promo.announced_at = utcnow()
    if not users:
        return 0
    from app.core.config import get_settings

    percent = promo.discount_value if promo.discount_type == DiscountType.PERCENT else None
    amount = None if percent else f"{promo.discount_value / 100:.2f} {get_settings().currency.upper()}"
    await notify(
        session,
        users,
        T.DEAL_NEARBY,
        {
            "promotion_id": str(promo.id),
            "company_id": str(company.id),
            "venue": company.name,
            "name": promo.name,
            "percent": percent,
            "amount": amount,
            "when_en": describe_when(promo, _DAYS_EN),
            "when_el": describe_when(promo, _DAYS_EL),
        },
        dedup_key=f"deal:{promo.id}",
        expires_at=utcnow() + timedelta(days=3),
    )
    return len(users)


async def announce_new_deals() -> None:
    """Scheduler entry point: deals that started running and weren't announced yet."""
    async with SessionFactory() as session, session.begin():
        rows = (
            await session.execute(
                select(Promotion, Company)
                .join(Company, Company.id == Promotion.company_id)
                .where(
                    Promotion.kind == PromotionKind.DEAL,
                    Promotion.announced_at.is_(None),
                    Promotion.ended_at.is_(None),
                    Promotion.is_paused.is_(False),
                    Promotion.starts_on <= utcnow().date() + timedelta(days=1),
                    Company.is_active.is_(True),
                )
                .order_by(Promotion.created_at)
                .limit(_BATCH)
                .with_for_update(of=Promotion, skip_locked=True)  # safe with several workers
            )
        ).all()
        uses = await uses_of(session, [p.id for p, _ in rows])
        for promo, company in rows:
            today = local_today(company)
            match state(promo, today, uses.get(promo.id, 0)):
                case PromotionState.RUNNING:
                    if promo.ends_on is not None and promo.ends_on <= today:
                        promo.announced_at = utcnow()  # its last day: too late to tell anyone
                        continue
                    sent = await announce(session, company, promo)
                    logger.info("Deal %s announced to %d players", promo.id, sent)
                case PromotionState.ENDED | PromotionState.USED_UP:
                    promo.announced_at = utcnow()  # never announce something that's over
                case _:
                    pass  # starts later in the venue's time zone, or paused: check again later
