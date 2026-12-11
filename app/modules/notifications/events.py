"""What happened → who should hear about it. Called by the feature modules inside their
transaction; every function here only queues notifications (see ``service.notify``)."""

import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import utcnow
from app.modules.notifications.catalog import NotificationType as T
from app.modules.notifications.service import announced, cancel_pending, notify, withdraw_batch_item

if TYPE_CHECKING:
    from app.modules.bookings.models import Booking
    from app.modules.companies.models import Company
    from app.modules.leagues.models import JoinRequest, League, LeagueInvite, Match, Team
    from app.modules.reviews.models import Review
    from app.modules.users.models import User

_EXCERPT = 140


def excerpt(text: str | None) -> str | None:
    if not text:
        return None
    text = " ".join(text.split())
    return text if len(text) <= _EXCERPT else text[: _EXCERPT - 1].rstrip() + "…"


# --- Bookings -------------------------------------------------------------------------------------


def booking_ref(booking_id: uuid.UUID) -> str:
    return f"booking:{booking_id}"


def booking_data(booking: "Booking") -> dict[str, Any]:
    """Snapshot of a booking (field and company must be loaded)."""
    return {
        "booking_id": str(booking.id),
        "company_id": str(booking.company_id),
        "reference": booking.reference,
        "venue": booking.company.name,
        "field": booking.field.name,
        "start": booking.start_at.isoformat(),
        "end": booking.end_at.isoformat(),
        "tz": booking.company.timezone,
        "cancel_hours": booking.company.cancellation_hours,
        "customer": booking.customer_name,
        "price": f"{booking.price_cents / 100:.2f} {booking.currency.upper()}",
        "paid_online": booking.payment_method == "online",
    }


def _venue_batch(booking: "Booking", kind: str) -> tuple[str, dict[str, Any]]:
    """Venue-side booking news is collected per venue: one item per booking."""
    data = booking_data(booking)
    return f"{kind}:{booking.company_id}", {
        "company_id": data["company_id"],
        "venue": data["venue"],
        "tz": data["tz"],
        "items": [data],
    }


async def booking_confirmed(session: AsyncSession, booking: "Booking") -> None:
    data = booking_data(booking)
    ref = booking_ref(booking.id)
    if booking.user_id is not None:
        await notify(
            session,
            booking.user_id,
            T.BOOKING_CONFIRMED,
            data,
            ref=ref,
            dedup_key=f"confirmed:{booking.id}",
            expires_at=booking.start_at,
        )
    owner_id = booking.company.owner_id
    if booking.created_by_id != owner_id:  # the venue doesn't need a push for a booking it entered itself
        batch_key, venue_data = _venue_batch(booking, "venue_bookings")
        await notify(
            session,
            owner_id,
            T.VENUE_NEW_BOOKING,
            venue_data,
            dedup_key=f"venue_new:{booking.id}",
            batch_key=batch_key,
            item_key="booking_id",
            expires_at=booking.end_at,
        )


async def booking_cancelled(session: AsyncSession, booking: "Booking") -> None:
    from app.modules.bookings.models import CancelledBy

    ref = booking_ref(booking.id)
    await cancel_pending(session, ref)  # reminders, unsent confirmations
    booking_id = str(booking.id)
    owner_id = booking.company.owner_id
    # A booking the venue hasn't heard about yet (held by quiet hours, or in a batch) is simply
    # taken out again: "new booking" followed by "booking cancelled" would be noise.
    await withdraw_batch_item(session, f"venue_bookings:{booking.company_id}", booking_id, "booking_id")
    if booking.end_at <= utcnow():
        return
    data = {
        **booking_data(booking),
        "reason": booking.cancellation_reason,
        "refunded": booking.payment_status == "refunded",
    }
    if booking.cancelled_by == CancelledBy.SYSTEM:
        data["by_platform"] = True
    if booking.cancelled_by in (CancelledBy.COMPANY, CancelledBy.SYSTEM) and booking.user_id is not None:
        await notify(session, booking.user_id, T.BOOKING_CANCELLED, data, ref=ref, dedup_key=f"cancelled:{booking.id}")
    elif booking.cancelled_by == CancelledBy.PLAYER and await announced(
        session, T.VENUE_NEW_BOOKING, "booking_id", booking_id, owner_id
    ):
        batch_key, venue_data = _venue_batch(booking, "venue_cancellations")
        venue_data["items"] = [data]
        await notify(
            session,
            owner_id,
            T.VENUE_BOOKING_CANCELLED,
            venue_data,
            dedup_key=f"venue_cancelled:{booking.id}",
            batch_key=batch_key,
            item_key="booking_id",
            expires_at=booking.end_at,
        )


# --- Venues and reviews ---------------------------------------------------------------------------


async def payouts_ready(session: AsyncSession, company: "Company") -> None:
    await notify(
        session,
        company.owner_id,
        T.VENUE_PAYOUTS_READY,
        {"company_id": str(company.id), "venue": company.name},
        dedup_key=f"payouts_ready:{company.id}",
    )


async def review_posted(session: AsyncSession, review: "Review", company: "Company", author_name: str) -> None:
    await notify(
        session,
        company.owner_id,
        T.VENUE_NEW_REVIEW,
        {
            "company_id": str(company.id),
            "venue": company.name,
            "items": [
                {
                    "review_id": str(review.id),
                    "rating": review.rating,
                    "author": author_name,
                    "excerpt": excerpt(review.comment),
                }
            ],
        },
        dedup_key=f"review:{review.id}",
        batch_key=f"venue_reviews:{company.id}",
        item_key="review_id",
        expires_at=utcnow() + timedelta(days=7),
    )


async def review_replied(session: AsyncSession, review: "Review", company: "Company") -> None:
    assert review.owner_replied_at is not None
    await notify(
        session,
        review.user_id,
        T.REVIEW_REPLY,
        {"company_id": str(company.id), "venue": company.name, "excerpt": excerpt(review.owner_reply)},
        # One notification per reply; editing a reply a minute later doesn't notify again.
        dedup_key=f"reply:{review.id}",
        expires_at=utcnow() + timedelta(days=7),
    )


# --- Leagues --------------------------------------------------------------------------------------


async def league_followers(
    session: AsyncSession, league_id: uuid.UUID, team_ids: Iterable[uuid.UUID | None] = ()
) -> set[uuid.UUID]:
    """Everyone following the league, plus everyone following one of the given teams."""
    from app.modules.leagues.models import LeagueFollow, TeamFollow

    teams = [t for t in team_ids if t is not None]
    query = select(LeagueFollow.user_id).where(LeagueFollow.league_id == league_id)
    if teams:
        query = union(query, select(TeamFollow.user_id).where(TeamFollow.team_id.in_(teams)))  # type: ignore[assignment]
    return set((await session.scalars(query)).all())


async def team_followers(session: AsyncSession, team_ids: Iterable[uuid.UUID | None]) -> set[uuid.UUID]:
    from app.modules.leagues.models import TeamFollow

    teams = [t for t in team_ids if t is not None]
    if not teams:
        return set()
    return set((await session.scalars(select(TeamFollow.user_id).where(TeamFollow.team_id.in_(teams)))).all())


def _team_names(match: "Match", teams: dict[uuid.UUID, "Team"]) -> tuple[str, str]:
    home = teams[match.home_team_id].name if match.home_team_id in teams else "?"
    away = teams[match.away_team_id].name if match.away_team_id in teams else "?"
    return home, away


async def fixtures_published(session: AsyncSession, league: "League", actor: "User") -> None:
    from app.modules.leagues.models import Team

    team_ids = (await session.scalars(select(Team.id).where(Team.league_id == league.id))).all()
    followers = await league_followers(session, league.id, team_ids) - {actor.id}
    # Fixtures drawn again after followers already saw them are an update, not news.
    updated = await announced(session, T.LEAGUE_FIXTURES, "league_id", str(league.id))
    await notify(
        session,
        followers,
        T.LEAGUE_FIXTURES,
        {"league_id": str(league.id), "league": league.name, "items": [], "updated": updated},
        batch_key=f"fixtures:{league.id}",
    )


async def match_changed(
    session: AsyncSession, league: "League", match: "Match", teams: dict[uuid.UUID, "Team"], actor: "User"
) -> None:
    await cancel_pending(session, f"match:{match.id}", [T.MATCH_REMINDER])
    if match.home_team_id is None or match.away_team_id is None:
        return  # bracket slot not decided yet: nobody follows a "?"
    if match.scheduled_at is not None and match.scheduled_at < utcnow() - timedelta(hours=12):
        return  # tidying up old fixtures isn't news
    home, away = _team_names(match, teams)
    followers = await league_followers(session, league.id, [match.home_team_id, match.away_team_id]) - {actor.id}
    item = {
        "match_id": str(match.id),
        "home": home,
        "away": away,
        "kickoff": match.scheduled_at.isoformat() if match.scheduled_at else None,
        "status": match.status.value,
        "location": match.location,
    }
    await notify(
        session,
        followers,
        T.MATCH_CHANGED,
        {"league_id": str(league.id), "league": league.name, "tz": league.timezone, "items": [item]},
        batch_key=f"changes:{league.id}",
    )


async def match_result(
    session: AsyncSession, league: "League", match: "Match", teams: dict[uuid.UUID, "Team"], actor: "User"
) -> None:
    await cancel_pending(session, f"match:{match.id}", [T.MATCH_REMINDER])
    home, away = _team_names(match, teams)
    followers = await league_followers(session, league.id, [match.home_team_id, match.away_team_id]) - {actor.id}
    item = {
        "match_id": str(match.id),
        "home": home,
        "away": away,
        "home_score": match.home_score,
        "away_score": match.away_score,
        # Followers already saw a score for this match: this one is a correction.
        "corrected": await announced(session, T.MATCH_RESULTS, "match_id", str(match.id)),
    }
    await notify(
        session,
        followers,
        T.MATCH_RESULTS,
        {"league_id": str(league.id), "league": league.name, "items": [item]},
        batch_key=f"results:{league.id}",
        expires_at=utcnow() + timedelta(days=2),
    )


async def result_cleared(session: AsyncSession, league: "League", match: "Match") -> None:
    """A result removed before followers were told about it is quietly withdrawn."""
    await withdraw_batch_item(session, f"results:{league.id}", str(match.id), "match_id")


# --- Joining leagues ------------------------------------------------------------------------------


async def league_invited(
    session: AsyncSession, league: "League", invite: "LeagueInvite", invitee_id: uuid.UUID, actor: "User | None"
) -> None:
    """``actor`` is None when the app itself asks (a league left without a main coordinator)."""
    await notify(
        session,
        invitee_id,
        T.LEAGUE_INVITE,
        {
            "invite_id": str(invite.id),
            "league_id": str(league.id),
            "league": league.name,
            "by": actor.full_name if actor else None,
            "role": invite.role.value,
        },
        ref=f"invite:{invite.id}",
        # A raised role is news again.
        dedup_key=f"invite:{invite.id}:{invite.role.value}",
    )


async def league_runners(session: AsyncSession, league_id: uuid.UUID, *, main_only: bool = False) -> set[uuid.UUID]:
    """The main coordinators and (unless ``main_only``) coordinators of a league."""
    from app.modules.leagues.models import LeagueMember, LeagueRole

    roles = [LeagueRole.MAIN] if main_only else [LeagueRole.MAIN, LeagueRole.COORDINATOR]
    query = select(LeagueMember.user_id).where(LeagueMember.league_id == league_id, LeagueMember.role.in_(roles))
    return set((await session.scalars(query)).all())


async def coordinator_left(session: AsyncSession, league: "League", leaver: "User") -> None:
    """A main coordinator's account went away: the other main coordinators should know."""
    await notify(
        session,
        await league_runners(session, league.id, main_only=True) - {leaver.id},
        T.LEAGUE_COORDINATOR_LEFT,
        {"league_id": str(league.id), "league": league.name, "name": leaver.full_name},
    )


async def league_invite_withdrawn(session: AsyncSession, invite_id: uuid.UUID) -> None:
    await cancel_pending(session, f"invite:{invite_id}")


async def join_requested(session: AsyncSession, league: "League", request: "JoinRequest", actor: "User") -> None:
    await notify(
        session,
        await league_runners(session, league.id) - {actor.id},
        T.LEAGUE_JOIN_REQUEST,
        {
            "league_id": str(league.id),
            "league": league.name,
            "items": [{"request_id": str(request.id), "team": request.team_name, "by": actor.full_name}],
        },
        batch_key=f"join:{league.id}",
        item_key="request_id",
    )


async def join_request_withdrawn(session: AsyncSession, league_id: uuid.UUID, request_id: uuid.UUID) -> None:
    await withdraw_batch_item(session, f"join:{league_id}", str(request_id), "request_id")


async def join_answered(session: AsyncSession, league: "League", request: "JoinRequest", *, approved: bool) -> None:
    await notify(
        session,
        request.user_id,
        T.LEAGUE_JOIN_ANSWERED,
        {
            "league_id": str(league.id),
            "league": league.name,
            "team": request.team_name,
            "approved": approved,
            "reason": request.decline_reason,
        },
        dedup_key=f"join-answer:{request.id}",
    )


# --- Account --------------------------------------------------------------------------------------


async def security_event(session: AsyncSession, user: "User", event: str, detail: str = "") -> None:
    await notify(session, user.id, T.SECURITY, {"event": event, "detail": detail})


async def new_sign_in(session: AsyncSession, user: "User", device_name: str | None, at: datetime) -> None:
    """Tell the person's other signed-in devices (the new one has not registered yet). With no other
    device there is nobody to warn, and the inbox shouldn't fill up with every sign-in."""
    from app.modules.notifications.models import PushDevice

    if await session.scalar(select(PushDevice.id).where(PushDevice.user_id == user.id).limit(1)) is None:
        return
    await notify(
        session,
        user.id,
        T.NEW_SIGN_IN,
        {"device": device_name, "at": at.isoformat()},
        expires_at=at + timedelta(days=1),
    )


async def member_removed(session: AsyncSession, league: "League", member_id: uuid.UUID) -> None:
    """Someone else took this person out of the league."""
    await notify(
        session,
        member_id,
        T.LEAGUE_REMOVED,
        {"league_id": str(league.id), "league": league.name, "public": league.is_public},
    )


async def coordinator_role_removed(
    session: AsyncSession, league: "League", member_id: uuid.UUID, actor: "User"
) -> None:
    """A main coordinator made this coordinator a plain member again."""
    await notify(
        session,
        member_id,
        T.LEAGUE_ROLE_REMOVED,
        {"league_id": str(league.id), "league": league.name, "by": actor.full_name},
    )


async def coordinators_changed(session: AsyncSession, league: "League", person: "User", change: str, role: str) -> None:
    """Tell the other main coordinators who joined as, or stopped being, a coordinator.

    ``change`` is ``joined`` (accepted an invitation to ``role``), ``stepped_down`` (now ``role``)
    or ``left``. Changes close together become one notification, one line per person.
    """
    await notify(
        session,
        await league_runners(session, league.id, main_only=True) - {person.id},
        T.LEAGUE_COORDINATORS,
        {
            "league_id": str(league.id),
            "league": league.name,
            "items": [{"user_id": str(person.id), "name": person.full_name, "change": change, "role": role}],
        },
        batch_key=f"coordinators:{league.id}",
        item_key="user_id",
    )
