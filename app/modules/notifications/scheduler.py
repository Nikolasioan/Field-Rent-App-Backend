"""Time-based notifications, found by scanning instead of being scheduled up front.

Each run looks for bookings and matches that have reached a reminder moment and queues the
notification with a dedup key, so running every minute on several workers never sends anything
twice, and a booking that was moved or cancelled simply stops matching.

- Day-before reminder: at 19:00 the evening before, in the player's time zone, when people plan
  their next day (not for bookings made that evening, nor if the game is less than 4 hours away).
- "Starts soon" reminder: 2 hours before (only for bookings made more than 3 hours ahead).
- Review prompt: an hour after the game, if the player hasn't reviewed that venue yet and wasn't
  asked about it in the last 30 days.
- Match day: 3 hours before kick-off, to followers of either team.
"""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import String, and_, cast, exists, func, select
from sqlalchemy.orm import selectinload

from app.core.database import SessionFactory
from app.core.time import utcnow
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.notifications.catalog import NotificationType as T
from app.modules.notifications.events import booking_data, booking_ref, team_followers
from app.modules.notifications.models import Notification, NotificationSettings
from app.modules.notifications.policy import zone
from app.modules.notifications.service import notify

_LIMIT = 500
EVENING = time(19, 0)
_DAY_REMINDER_MIN_LEAD = timedelta(hours=4)  # closer than this, the "starts soon" reminder covers it


def evening_before(start_at: datetime, tz: ZoneInfo) -> datetime:
    """When the day-before reminder goes out: 19:00 the evening before, in the player's time zone."""
    day_before = start_at.astimezone(tz).date() - timedelta(days=1)
    return datetime.combine(day_before, EVENING, tzinfo=tz).astimezone(UTC)


async def queue_booking_reminders() -> None:
    now = utcnow()
    async with SessionFactory() as session, session.begin():
        base = (
            select(Booking)
            .where(Booking.status == BookingStatus.CONFIRMED, Booking.user_id.is_not(None))
            .options(selectinload(Booking.field), selectinload(Booking.company))
            .limit(_LIMIT)
        )
        # The evening before is at most ~29 hours ahead (a 23:59 game, 19:00 the day before).
        reminded = exists().where(
            Notification.dedup_key == func.concat("reminder_day:", cast(Booking.id, String)),
            Notification.user_id == Booking.user_id,
        )
        upcoming = (
            await session.scalars(
                base.where(
                    Booking.start_at > now + _DAY_REMINDER_MIN_LEAD,
                    Booking.start_at <= now + timedelta(hours=30),
                    ~reminded,
                ).order_by(Booking.start_at)
            )
        ).all()
        zones = {
            user_id: tz
            for user_id, tz in (
                await session.execute(
                    select(NotificationSettings.user_id, NotificationSettings.timezone).where(
                        NotificationSettings.user_id.in_({b.user_id for b in upcoming})
                    )
                )
            ).all()
        }
        for booking in upcoming:
            assert booking.user_id is not None
            send_at = evening_before(booking.start_at, zone(zones.get(booking.user_id)))
            # Only when it's time, and not for a booking made that evening (it's fresh in mind).
            if now < send_at or booking.created_at > send_at - timedelta(hours=1):
                continue
            await notify(
                session,
                booking.user_id,
                T.BOOKING_REMINDER_DAY,
                booking_data(booking),
                ref=booking_ref(booking.id),
                dedup_key=f"reminder_day:{booking.id}",
                expires_at=booking.start_at - _DAY_REMINDER_MIN_LEAD,
            )
        soon = (
            await session.scalars(
                base.where(
                    Booking.start_at > now + timedelta(minutes=30),
                    Booking.start_at <= now + timedelta(hours=2),
                    Booking.created_at <= Booking.start_at - timedelta(hours=3),
                )
            )
        ).all()
        for booking in soon:
            assert booking.user_id is not None
            await notify(
                session,
                booking.user_id,
                T.BOOKING_REMINDER_SOON,
                booking_data(booking),
                ref=booking_ref(booking.id),
                dedup_key=f"reminder_soon:{booking.id}",
                expires_at=booking.start_at,
            )


async def queue_review_prompts() -> None:
    from app.modules.reviews.models import Review

    now = utcnow()
    async with SessionFactory() as session, session.begin():
        reviewed = exists().where(Review.company_id == Booking.company_id, Review.user_id == Booking.user_id)
        recently_asked = exists().where(
            Notification.user_id == Booking.user_id,
            Notification.type == T.REVIEW_PROMPT.value,
            Notification.created_at > now - timedelta(days=30),
            Notification.ref == func.concat("company:", cast(Booking.company_id, String)),
        )
        bookings = (
            await session.scalars(
                select(Booking)
                .where(
                    Booking.status == BookingStatus.CONFIRMED,
                    Booking.user_id.is_not(None),
                    Booking.no_show.is_(False),
                    Booking.start_at > now - timedelta(days=3),
                    Booking.end_at <= now - timedelta(hours=1),
                    Booking.end_at > now - timedelta(days=2),
                    ~reviewed,
                    ~recently_asked,
                )
                .options(selectinload(Booking.company))
                .order_by(Booking.end_at.desc())
                .limit(_LIMIT)
            )
        ).all()
        asked: set[tuple[object, object]] = set()
        for booking in bookings:
            key = (booking.user_id, booking.company_id)
            if key in asked:
                continue  # two bookings at the same venue: one prompt
            asked.add(key)
            assert booking.user_id is not None
            await notify(
                session,
                booking.user_id,
                T.REVIEW_PROMPT,
                {"company_id": str(booking.company_id), "venue": booking.company.name, "booking_id": str(booking.id)},
                ref=f"company:{booking.company_id}",
                dedup_key=f"review_prompt:{booking.id}",
                expires_at=booking.end_at + timedelta(days=3),
            )


async def queue_match_reminders() -> None:
    from app.modules.leagues.models import League, Match, MatchStatus, Team

    now = utcnow()
    async with SessionFactory() as session, session.begin():
        rows = (
            await session.execute(
                select(Match, League)
                .join(League, League.id == Match.league_id)
                .where(
                    Match.status == MatchStatus.SCHEDULED,
                    Match.scheduled_at > now + timedelta(minutes=30),
                    Match.scheduled_at <= now + timedelta(hours=3),
                    and_(Match.home_team_id.is_not(None), Match.away_team_id.is_not(None)),
                )
                .limit(_LIMIT)
            )
        ).all()
        for match, league in rows:
            assert match.scheduled_at is not None
            # Match-day reminders go to team followers only: a league follower may follow 40 teams.
            followers = await team_followers(session, [match.home_team_id, match.away_team_id])
            if not followers:
                continue
            teams = {
                t.id: t.name
                for t in (
                    await session.scalars(select(Team).where(Team.id.in_([match.home_team_id, match.away_team_id])))
                ).all()
            }
            await notify(
                session,
                followers,
                T.MATCH_REMINDER,
                {
                    "match_id": str(match.id),
                    "league_id": str(league.id),
                    "league": league.name,
                    "home": teams.get(match.home_team_id, "?"),  # type: ignore[arg-type]
                    "away": teams.get(match.away_team_id, "?"),  # type: ignore[arg-type]
                    "kickoff": match.scheduled_at.isoformat(),
                    "tz": league.timezone,
                    "location": match.location,
                },
                ref=f"match:{match.id}",
                # A rescheduled match gets a new reminder for its new time.
                dedup_key=f"match_reminder:{match.id}:{int(match.scheduled_at.timestamp())}",
                expires_at=match.scheduled_at,
            )


async def run_scheduled() -> None:
    from app.modules.insights.weekly import queue_weekly_summaries
    from app.modules.promotions.announcements import announce_new_deals

    await queue_booking_reminders()
    await queue_review_prompts()
    await queue_match_reminders()
    await queue_weekly_summaries()
    await announce_new_deals()
