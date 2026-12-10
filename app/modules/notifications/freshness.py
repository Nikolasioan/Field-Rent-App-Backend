"""Last check before a notification is worded and sent: is it still true?

A notification can wait (quiet hours, a batch window, a throttle) while the world moves on: a
booking is cancelled, a result is corrected, a review is deleted, a match is moved. Right before
delivery each type re-reads what it is about and either refreshes its details or is dropped, so a
push never announces something that is no longer the case.
"""

import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.notifications.catalog import NotificationType as T
from app.modules.notifications.models import Notification

Data = dict[str, Any]
Check = Callable[[AsyncSession, Notification], Awaitable[Data | None]]


def _id(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _same_time(iso: str | None, at: datetime | None) -> bool:
    if iso is None or at is None:
        return iso is None and at is None
    return datetime.fromisoformat(iso) == at


async def _booking_still_on(session: AsyncSession, n: Notification) -> Data | None:
    """Confirmations and reminders: only for a booking that is still confirmed, at that time."""
    from app.modules.bookings.models import Booking, BookingStatus

    booking_id = _id(n.data.get("booking_id"))
    booking = await session.get(Booking, booking_id) if booking_id else None
    if booking is None or booking.status != BookingStatus.CONFIRMED:
        return None
    if not _same_time(n.data.get("start"), booking.start_at):
        return None
    return n.data


async def _venue_bookings(session: AsyncSession, n: Notification) -> Data | None:
    """New bookings for a venue: drop the ones cancelled in the meantime."""
    from app.modules.bookings.models import Booking, BookingStatus

    items = n.data.get("items") or [n.data]
    ids = [i for i in (_id(item.get("booking_id")) for item in items) if i is not None]
    confirmed = select(Booking.id).where(Booking.id.in_(ids), Booking.status == BookingStatus.CONFIRMED)
    live = {str(b) for b in (await session.scalars(confirmed)).all()}
    kept = [item for item in items if item.get("booking_id") in live]
    if not kept:
        return None
    return {**n.data, "items": kept} if "items" in n.data else n.data


async def _review_prompt(session: AsyncSession, n: Notification) -> Data | None:
    """No "how was your game?" once the person has reviewed the venue (maybe from the booking page)."""
    from app.modules.reviews.models import Review

    reviewed = await session.scalar(
        select(Review.id).where(Review.user_id == n.user_id, Review.company_id == _id(n.data.get("company_id")))
    )
    return None if reviewed is not None else n.data


async def _review_reply(session: AsyncSession, n: Notification) -> Data | None:
    """The reply as it reads now; nothing if it was removed."""
    from app.modules.notifications.events import excerpt
    from app.modules.reviews.models import Review

    review = await session.scalar(
        select(Review).where(Review.user_id == n.user_id, Review.company_id == _id(n.data.get("company_id")))
    )
    if review is None or not review.owner_reply:
        return None
    return {**n.data, "excerpt": excerpt(review.owner_reply)}


async def _venue_reviews(session: AsyncSession, n: Notification) -> Data | None:
    """Reviews as they read now (an author may edit within minutes); deleted ones are left out."""
    from app.modules.notifications.events import excerpt
    from app.modules.reviews.models import Review

    items = n.data.get("items") or []
    ids = [i for i in (_id(item.get("review_id")) for item in items) if i is not None]
    reviews = {str(r.id): r for r in (await session.scalars(select(Review).where(Review.id.in_(ids)))).all()}
    kept = [
        {**item, "rating": reviews[item["review_id"]].rating, "excerpt": excerpt(reviews[item["review_id"]].comment)}
        for item in items
        if item.get("review_id") in reviews
    ]
    if not kept:
        return None if items else n.data  # rows from before reviews were batched have no items
    return {**n.data, "items": kept}


async def _match_reminder(session: AsyncSession, n: Notification) -> Data | None:
    from app.modules.leagues.models import Match, MatchStatus

    match_id = _id(n.data.get("match_id"))
    match = await session.get(Match, match_id) if match_id else None
    if match is None or match.status != MatchStatus.SCHEDULED:
        return None
    if not _same_time(n.data.get("kickoff"), match.scheduled_at):
        return None
    return {**n.data, "location": match.location}


async def _match_changes(session: AsyncSession, n: Notification) -> Data | None:
    """Each changed match as it stands now; matches played or deleted since are left out."""
    from app.modules.leagues.models import Match, MatchStatus

    items = n.data.get("items") or []
    ids = [i for i in (_id(item.get("match_id")) for item in items) if i is not None]
    matches = {str(m.id): m for m in (await session.scalars(select(Match).where(Match.id.in_(ids)))).all()}
    kept = []
    for item in items:
        match = matches.get(item.get("match_id", ""))
        if match is None or match.status == MatchStatus.COMPLETED:
            continue
        kept.append(
            {
                **item,
                "kickoff": match.scheduled_at.isoformat() if match.scheduled_at else None,
                "status": match.status.value,
                "location": match.location,
            }
        )
    return {**n.data, "items": kept} if kept else None


async def _match_results(session: AsyncSession, n: Notification) -> Data | None:
    """The score as it stands now; results cleared since are left out."""
    from app.modules.leagues.models import Match, MatchStatus

    items = n.data.get("items") or []
    ids = [i for i in (_id(item.get("match_id")) for item in items) if i is not None]
    matches = {str(m.id): m for m in (await session.scalars(select(Match).where(Match.id.in_(ids)))).all()}
    kept = []
    for item in items:
        match = matches.get(item.get("match_id", ""))
        if match is None or match.status != MatchStatus.COMPLETED or match.home_score is None:
            continue
        kept.append({**item, "home_score": match.home_score, "away_score": match.away_score})
    return {**n.data, "items": kept} if kept else None


async def _league_exists(session: AsyncSession, n: Notification) -> Data | None:
    from app.modules.leagues.models import League

    league_id = _id(n.data.get("league_id"))
    return n.data if league_id and await session.get(League, league_id) is not None else None


async def _invite_open(session: AsyncSession, n: Notification) -> Data | None:
    from app.modules.leagues.models import LeagueInvite

    invite_id = _id(n.data.get("invite_id"))
    return n.data if invite_id and await session.get(LeagueInvite, invite_id) is not None else None


async def _join_requests(session: AsyncSession, n: Notification) -> Data | None:
    """Only requests still waiting for an answer."""
    from app.modules.leagues.models import JoinRequest, JoinRequestStatus

    items = n.data.get("items") or []
    ids = [i for i in (_id(item.get("request_id")) for item in items) if i is not None]
    waiting = {
        str(i)
        for i in (
            await session.scalars(
                select(JoinRequest.id).where(JoinRequest.id.in_(ids), JoinRequest.status == JoinRequestStatus.PENDING)
            )
        ).all()
    }
    kept = [item for item in items if item.get("request_id") in waiting]
    return {**n.data, "items": kept} if kept else None


async def _still_removed(session: AsyncSession, n: Notification) -> Data | None:
    """Not if they're back in the league by now."""
    from app.modules.leagues.models import LeagueMember

    league_id = _id(n.data.get("league_id"))
    if league_id is None or await session.get(LeagueMember, (league_id, n.user_id)) is not None:
        return None
    return n.data


async def _still_member_only(session: AsyncSession, n: Notification) -> Data | None:
    """Not if they've been made a coordinator again, or are no longer in the league at all."""
    from app.modules.leagues.models import LeagueMember, LeagueRole

    league_id = _id(n.data.get("league_id"))
    membership = await session.get(LeagueMember, (league_id, n.user_id)) if league_id else None
    return n.data if membership is not None and membership.role is LeagueRole.MEMBER else None


async def _venue_still_owned(session: AsyncSession, n: Notification) -> Data | None:
    """A weekly summary only while the venue exists and still belongs to this person."""
    from app.modules.companies.models import Company

    company_id = _id(n.data.get("company_id"))
    company = await session.get(Company, company_id) if company_id else None
    return n.data if company is not None and company.owner_id == n.user_id else None


async def _deal_still_on(session: AsyncSession, n: Notification) -> Data | None:
    """A deal is announced only while players can still get it, at a venue that is still open."""
    from app.modules.companies.models import Company
    from app.modules.promotions.models import Promotion
    from app.modules.promotions.rules import PromotionState, state
    from app.modules.promotions.service import local_today, uses_of

    promotion_id = _id(n.data.get("promotion_id"))
    promo = await session.get(Promotion, promotion_id) if promotion_id else None
    company = await session.get(Company, promo.company_id) if promo else None
    if promo is None or company is None or not company.is_active:
        return None
    uses = (await uses_of(session, [promo.id])).get(promo.id, 0)
    return n.data if state(promo, local_today(company), uses) == PromotionState.RUNNING else None


_CHECKS: dict[T, Check] = {
    T.BOOKING_CONFIRMED: _booking_still_on,
    T.BOOKING_REMINDER_DAY: _booking_still_on,
    T.BOOKING_REMINDER_SOON: _booking_still_on,
    T.VENUE_NEW_BOOKING: _venue_bookings,
    T.REVIEW_PROMPT: _review_prompt,
    T.REVIEW_REPLY: _review_reply,
    T.VENUE_NEW_REVIEW: _venue_reviews,
    T.VENUE_WEEKLY_SUMMARY: _venue_still_owned,
    T.LEAGUE_FIXTURES: _league_exists,
    T.MATCH_CHANGED: _match_changes,
    T.MATCH_REMINDER: _match_reminder,
    T.MATCH_RESULTS: _match_results,
    T.LEAGUE_INVITE: _invite_open,
    T.LEAGUE_JOIN_REQUEST: _join_requests,
    T.LEAGUE_REMOVED: _still_removed,
    T.LEAGUE_ROLE_REMOVED: _still_member_only,
    T.LEAGUE_COORDINATORS: _league_exists,
    T.DEAL_NEARBY: _deal_still_on,
}


async def refresh(session: AsyncSession, n: Notification) -> Data | None:
    """Up-to-date data for the notification, or None if it should not be sent any more.

    Cancellations, payouts and security alerts describe a moment that already happened: they are
    always true and pass through unchanged.
    """
    check = _CHECKS.get(T(n.type))
    return await check(session, n) if check is not None else n.data
