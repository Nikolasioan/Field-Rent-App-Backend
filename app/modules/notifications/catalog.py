"""Every notification the app sends: its category (the switch people control), how urgent it is,
and how long it stays worth delivering.

Urgency decides timing:

- CRITICAL: sent at once, day or night, never capped (account security, a venue cancelling your
  booking).
- HIGH: sent at once, but held until the end of the person's quiet hours, and counted in the hourly
  cap (confirmations, reminders, new bookings for a venue, fixture changes, results).
- LOW: only between 09:00 and 21:00 in the person's time zone, outside quiet hours, and at most a
  few per day (review prompts, replies to reviews, new fixture lists).
"""

from dataclasses import dataclass
from enum import IntEnum, StrEnum


class Category(StrEnum):
    """Matches the Android notification channel ids, one switch per category in the app settings."""

    BOOKINGS = "bookings"  # your bookings confirmed or cancelled by the venue
    REMINDERS = "reminders"  # the day before and two hours before your game
    REVIEWS = "reviews"  # "how was your game?" and venue replies to your review
    LEAGUES = "leagues"  # leagues and teams you follow
    DEALS = "deals"  # a venue near you that you'd play at has a new deal (at most weekly per venue)
    VENUE_BOOKINGS = "venue_bookings"  # owners: new and cancelled bookings, payouts, weekly summary
    VENUE_REVIEWS = "venue_reviews"  # owners: new reviews
    ACCOUNT = "account"  # security alerts, always on


PLAYER_CATEGORIES = (Category.BOOKINGS, Category.REMINDERS, Category.REVIEWS, Category.LEAGUES, Category.DEALS)
OWNER_CATEGORIES = (Category.VENUE_BOOKINGS, Category.VENUE_REVIEWS)
ALWAYS_ON = frozenset({Category.ACCOUNT})


class Urgency(IntEnum):
    LOW = 0
    HIGH = 1
    CRITICAL = 2


class NotificationType(StrEnum):
    BOOKING_CONFIRMED = "booking_confirmed"
    BOOKING_CANCELLED = "booking_cancelled"  # by the venue
    BOOKING_REMINDER_DAY = "booking_reminder_day"
    BOOKING_REMINDER_SOON = "booking_reminder_soon"
    REVIEW_PROMPT = "review_prompt"
    REVIEW_REPLY = "review_reply"
    VENUE_NEW_BOOKING = "venue_new_booking"
    VENUE_BOOKING_CANCELLED = "venue_booking_cancelled"  # by the player
    VENUE_PAYOUTS_READY = "venue_payouts_ready"
    VENUE_NEW_REVIEW = "venue_new_review"
    VENUE_WEEKLY_SUMMARY = "venue_weekly_summary"  # owners: Monday morning, how last week went
    DEAL_NEARBY = "deal_nearby"  # players: a new deal at a venue near them, for a sport they play
    LEAGUE_FIXTURES = "league_fixtures"
    MATCH_CHANGED = "match_changed"
    MATCH_REMINDER = "match_reminder"
    MATCH_RESULTS = "match_results"
    LEAGUE_INVITE = "league_invite"  # invited to a private league
    LEAGUE_JOIN_REQUEST = "league_join_request"  # organizers: a team asks to join
    LEAGUE_JOIN_ANSWERED = "league_join_answered"  # your team's request was approved or declined
    LEAGUE_COORDINATOR_LEFT = "league_coordinator_left"  # main coordinators: another one's account was deleted
    LEAGUE_REMOVED = "league_removed"  # you were taken out of a league
    LEAGUE_ROLE_REMOVED = "league_role_removed"  # a main coordinator took your coordinator role away
    LEAGUE_COORDINATORS = "league_coordinators"  # main coordinators: someone joined as, or stopped being, a coordinator
    NEW_SIGN_IN = "new_sign_in"
    SECURITY = "security"


@dataclass(frozen=True)
class Spec:
    category: Category
    urgency: Urgency
    # Sent even during quiet hours: replies to something the person is doing right now.
    ignores_quiet_hours: bool = False
    # Wait this long before sending, so quick follow-up edits are merged into one notification.
    batch_seconds: int = 0
    # The first one goes out at once; more of the same kind within this window are collected and
    # sent together when it ends ("3 new bookings"), so a busy evening is not a stream of pushes.
    throttle_seconds: int = 0


SPECS: dict[NotificationType, Spec] = {
    NotificationType.BOOKING_CONFIRMED: Spec(Category.BOOKINGS, Urgency.HIGH, ignores_quiet_hours=True),
    NotificationType.BOOKING_CANCELLED: Spec(Category.BOOKINGS, Urgency.CRITICAL),
    NotificationType.BOOKING_REMINDER_DAY: Spec(Category.REMINDERS, Urgency.HIGH),
    NotificationType.BOOKING_REMINDER_SOON: Spec(Category.REMINDERS, Urgency.HIGH),
    NotificationType.REVIEW_PROMPT: Spec(Category.REVIEWS, Urgency.LOW),
    NotificationType.REVIEW_REPLY: Spec(Category.REVIEWS, Urgency.LOW),
    NotificationType.VENUE_NEW_BOOKING: Spec(Category.VENUE_BOOKINGS, Urgency.HIGH, throttle_seconds=10 * 60),
    NotificationType.VENUE_BOOKING_CANCELLED: Spec(Category.VENUE_BOOKINGS, Urgency.HIGH, throttle_seconds=10 * 60),
    NotificationType.VENUE_PAYOUTS_READY: Spec(Category.VENUE_BOOKINGS, Urgency.HIGH),
    NotificationType.VENUE_NEW_REVIEW: Spec(Category.VENUE_REVIEWS, Urgency.LOW, throttle_seconds=60 * 60),
    NotificationType.VENUE_WEEKLY_SUMMARY: Spec(Category.VENUE_BOOKINGS, Urgency.LOW),
    # Marketing, so the gentlest kind: daytime only, inside the daily cap, and easy to switch off.
    NotificationType.DEAL_NEARBY: Spec(Category.DEALS, Urgency.LOW),
    # Organizers often regenerate fixtures or fix a typo right after: wait before telling followers.
    NotificationType.LEAGUE_FIXTURES: Spec(Category.LEAGUES, Urgency.LOW, batch_seconds=15 * 60),
    NotificationType.MATCH_CHANGED: Spec(Category.LEAGUES, Urgency.HIGH, batch_seconds=5 * 60),
    NotificationType.MATCH_REMINDER: Spec(Category.LEAGUES, Urgency.HIGH),
    # Results entered one after another become a single "5 new results" notification.
    NotificationType.MATCH_RESULTS: Spec(Category.LEAGUES, Urgency.HIGH, batch_seconds=5 * 60),
    NotificationType.LEAGUE_INVITE: Spec(Category.LEAGUES, Urgency.HIGH),
    # A league opening for requests can bring several at once: the first is sent, the rest collected.
    NotificationType.LEAGUE_JOIN_REQUEST: Spec(Category.LEAGUES, Urgency.HIGH, throttle_seconds=10 * 60),
    NotificationType.LEAGUE_JOIN_ANSWERED: Spec(Category.LEAGUES, Urgency.HIGH),
    NotificationType.LEAGUE_COORDINATOR_LEFT: Spec(Category.LEAGUES, Urgency.LOW),
    NotificationType.LEAGUE_REMOVED: Spec(Category.LEAGUES, Urgency.HIGH),
    NotificationType.LEAGUE_ROLE_REMOVED: Spec(Category.LEAGUES, Urgency.HIGH),
    # Good to know, never urgent: changes within half an hour arrive as one notification.
    NotificationType.LEAGUE_COORDINATORS: Spec(Category.LEAGUES, Urgency.LOW, batch_seconds=30 * 60),
    NotificationType.NEW_SIGN_IN: Spec(Category.ACCOUNT, Urgency.CRITICAL),
    NotificationType.SECURITY: Spec(Category.ACCOUNT, Urgency.CRITICAL),
}
