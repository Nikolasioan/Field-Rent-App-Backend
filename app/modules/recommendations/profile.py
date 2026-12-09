"""A person's taste, learned from their own activity.

Every signal is weighted by how strong an intent it shows (a booking says more than a page view)
and fades with age, so the profile follows people as their habits change. The queries are bounded
(time window and row limits) and use the per-user indexes, so building a profile stays cheap however
long someone has used the app.
"""

import math
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import utcnow
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.companies.models import Company
from app.modules.favorites.models import Favorite
from app.modules.fields.models import Field, Sport
from app.modules.leagues.models import League, LeagueFollow, Team, TeamFollow
from app.modules.recommendations.models import VenueView
from app.modules.reviews.models import Review
from app.modules.users.models import User

# How much each signal says about a person's taste.
BOOKING_SPORT, BOOKING_VENUE = 3.0, 2.0
FAVORITE_SPORT, FAVORITE_VENUE = 1.5, 3.0
LIKED_REVIEW_SPORT, LIKED_REVIEW_VENUE = 1.0, 2.0
VIEW_SPORT, VIEW_VENUE = 0.2, 0.4
FOLLOW_SPORT, FOLLOW_VENUE = 1.5, 1.0

# Half-lives: habits shown by bookings last longer than browsing.
BOOKING_HALF_LIFE_DAYS = 90
VIEW_HALF_LIFE_DAYS = 21

BOOKING_WINDOW = timedelta(days=365)
VIEW_WINDOW = timedelta(days=90)
MAX_BOOKINGS = 200
MAX_VIEWS = 100
MAX_VENUES = 50  # venues carried into the ranking query

# Total signal at which personal factors get their full say (about three bookings).
FULL_CONFIDENCE_SIGNAL = 8.0
# Habits (days, hour, price) need at least this much booking weight before they count.
MIN_HABIT_WEIGHT = 1.5
WEEKDAY_SHARE = 0.2
HOUR_SHARE = 0.35
LIKED_RATING, DISLIKED_RATING = 4, 2


@dataclass(frozen=True)
class TasteProfile:
    sports: dict[Sport, float] = field(default_factory=dict)  # shares that add up to 1
    venues: dict[uuid.UUID, float] = field(default_factory=dict)  # 0..1, strongest venue is 1
    played_venues: frozenset[uuid.UUID] = frozenset()
    avoided_venues: frozenset[uuid.UUID] = frozenset()  # rated 1 or 2 stars
    weekdays: frozenset[int] = frozenset()  # ISO weekdays (1 = Monday) the person usually plays
    hour: int | None = None  # usual start hour, venue local time
    typical_price_cents: int | None = None  # usual price of one slot
    home: tuple[float, float] | None = None  # centre of the venues the person plays at
    confidence: float = 0.0  # 0..1: how much the personal factors are trusted

    @property
    def is_empty(self) -> bool:
        return self.confidence == 0.0 and not self.avoided_venues

    def top_sport(self, among: Iterable[Sport]) -> Sport | None:
        candidates = [(self.sports.get(s, 0.0), s) for s in among]
        best = max(candidates, default=(0.0, None))
        return best[1] if best[0] > 0 else None


EMPTY_PROFILE = TasteProfile()


def _decay(at: datetime, now: datetime, half_life_days: float) -> float:
    age_days = max(0.0, (now - at).total_seconds() / 86400)
    return float(0.5 ** (age_days / half_life_days))


class _Accumulator:
    def __init__(self) -> None:
        self.sports: dict[Sport, float] = defaultdict(float)
        self.venues: dict[uuid.UUID, float] = defaultdict(float)
        self.weekdays: dict[int, float] = defaultdict(float)
        self.hours: dict[int, float] = defaultdict(float)
        self.prices: list[tuple[float, float]] = []  # (price per slot, weight)
        self.coords: list[tuple[float, float, float]] = []  # (lat, lng, weight)
        self.habit_weight = 0.0
        self.total = 0.0

    def add_sports(self, sports: Iterable[Sport], weight: float) -> None:
        unique = set(sports)
        for sport in unique:
            self.sports[sport] += weight / len(unique)
        if unique:
            self.total += weight

    def add_venue(self, venue_id: uuid.UUID | None, weight: float) -> None:
        if venue_id is not None:
            self.venues[venue_id] += weight
            self.total += weight


async def build_profile(session: AsyncSession, user: User | None) -> TasteProfile:
    """Learn the person's taste. Guests and people who turned personalisation off get an empty one."""
    if user is None or not user.personalization_enabled:
        return EMPTY_PROFILE
    now = utcnow()
    acc = _Accumulator()
    played: set[uuid.UUID] = set()
    await _add_bookings(session, user.id, now, acc, played)
    await _add_favorites(session, user.id, acc)
    avoided = await _add_reviews(session, user.id, acc)
    await _add_views(session, user.id, now, acc)
    await _add_follows(session, user.id, acc)
    return _finish(acc, played, avoided)


async def _add_bookings(
    session: AsyncSession, user_id: uuid.UUID, now: datetime, acc: _Accumulator, played: set[uuid.UUID]
) -> None:
    rows = (
        await session.execute(
            select(
                Booking.company_id,
                Booking.start_at,
                Booking.slot_count,
                Booking.price_cents,
                Field.sport,
                Company.timezone,
                Company.latitude,
                Company.longitude,
            )
            .join(Field, Field.id == Booking.field_id)
            .join(Company, Company.id == Booking.company_id)
            .where(
                Booking.user_id == user_id,
                Booking.status == BookingStatus.CONFIRMED,
                Booking.start_at >= now - BOOKING_WINDOW,
            )
            .order_by(Booking.start_at.desc())
            .limit(MAX_BOOKINGS)
        )
    ).all()
    for company_id, start_at, slot_count, price_cents, sport, tz, lat, lng in rows:
        weight = _decay(start_at, now, BOOKING_HALF_LIFE_DAYS)  # upcoming bookings count in full
        acc.add_sports([sport], BOOKING_SPORT * weight)
        acc.add_venue(company_id, BOOKING_VENUE * weight)
        played.add(company_id)
        local = start_at.astimezone(ZoneInfo(tz))
        acc.weekdays[local.isoweekday()] += weight
        acc.hours[local.hour] += weight
        acc.habit_weight += weight
        if slot_count > 0 and price_cents > 0:
            acc.prices.append((price_cents / slot_count, weight))
        if lat is not None and lng is not None:
            acc.coords.append((lat, lng, weight))


async def _venue_sports(session: AsyncSession, venue_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, set[Sport]]:
    ids = list(set(venue_ids))
    result: dict[uuid.UUID, set[Sport]] = defaultdict(set)
    if ids:
        rows = await session.execute(
            select(Field.company_id, Field.sport).where(Field.company_id.in_(ids), Field.is_active.is_(True)).distinct()
        )
        for company_id, sport in rows:
            result[company_id].add(sport)
    return result


async def _add_favorites(session: AsyncSession, user_id: uuid.UUID, acc: _Accumulator) -> None:
    # A favourite is a standing choice, so it does not fade; removing it removes the signal.
    venue_ids = (
        await session.scalars(
            select(Favorite.company_id)
            .join(Company, Company.id == Favorite.company_id)
            .where(Favorite.user_id == user_id, Company.is_active.is_(True))
        )
    ).all()
    sports = await _venue_sports(session, venue_ids)
    for company_id in venue_ids:
        acc.add_venue(company_id, FAVORITE_VENUE)
        acc.add_sports(sports[company_id], FAVORITE_SPORT)


async def _add_reviews(session: AsyncSession, user_id: uuid.UUID, acc: _Accumulator) -> set[uuid.UUID]:
    rows = (await session.execute(select(Review.company_id, Review.rating).where(Review.user_id == user_id))).all()
    liked = [company_id for company_id, rating in rows if rating >= LIKED_RATING]
    sports = await _venue_sports(session, liked)
    for company_id in liked:
        acc.add_venue(company_id, LIKED_REVIEW_VENUE)
        acc.add_sports(sports[company_id], LIKED_REVIEW_SPORT)
    return {company_id for company_id, rating in rows if rating <= DISLIKED_RATING}


async def _add_views(session: AsyncSession, user_id: uuid.UUID, now: datetime, acc: _Accumulator) -> None:
    rows = (
        await session.execute(
            select(VenueView.company_id, VenueView.view_count, VenueView.last_viewed_at)
            .where(VenueView.user_id == user_id, VenueView.last_viewed_at >= now - VIEW_WINDOW)
            .order_by(VenueView.last_viewed_at.desc())
            .limit(MAX_VIEWS)
        )
    ).all()
    sports = await _venue_sports(session, (r[0] for r in rows))
    for company_id, count, last_viewed_at in rows:
        # Diminishing returns: the fifth visit says little more than the third.
        weight = _decay(last_viewed_at, now, VIEW_HALF_LIFE_DAYS) * math.log2(1 + min(count, 15))
        acc.add_venue(company_id, VIEW_VENUE * weight)
        acc.add_sports(sports[company_id], VIEW_SPORT * weight)


async def _add_follows(session: AsyncSession, user_id: uuid.UUID, acc: _Accumulator) -> None:
    followed = union(
        select(LeagueFollow.league_id.label("league_id")).where(LeagueFollow.user_id == user_id),
        select(Team.league_id.label("league_id"))
        .join(TeamFollow, TeamFollow.team_id == Team.id)
        .where(TeamFollow.user_id == user_id),
    ).subquery()
    rows = (
        await session.execute(select(League.sport, League.company_id).join(followed, followed.c.league_id == League.id))
    ).all()
    for sport, company_id in rows:
        acc.add_sports([sport], FOLLOW_SPORT)
        acc.add_venue(company_id, FOLLOW_VENUE)


def _weighted_median(values: list[tuple[float, float]]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    half = sum(w for _, w in ordered) / 2
    running = 0.0
    for value, weight in ordered:
        running += weight
        if running >= half:
            return value
    return ordered[-1][0]


def _usual_hour(hours: dict[int, float]) -> int | None:
    total = sum(hours.values())
    if total <= 0:
        return None
    # Score each hour with its neighbours so 19:00 and 20:00 players count as one evening habit.
    best_hour, best_share = None, 0.0
    for hour in hours:
        share = (hours[hour] + 0.5 * (hours.get(hour - 1, 0.0) + hours.get(hour + 1, 0.0))) / total
        if share > best_share:
            best_hour, best_share = hour, share
    return best_hour if best_share >= HOUR_SHARE else None


def _home(coords: list[tuple[float, float, float]]) -> tuple[float, float] | None:
    """Where the person usually plays: the weighted median of their venues, which unlike a mean is not
    pulled into the middle of nowhere by one booking on holiday."""
    lat = _weighted_median([(c[0], c[2]) for c in coords])
    lng = _weighted_median([(c[1], c[2]) for c in coords])
    return (lat, lng) if lat is not None and lng is not None else None


def _finish(acc: _Accumulator, played: set[uuid.UUID], avoided: set[uuid.UUID]) -> TasteProfile:
    for venue_id in avoided:
        acc.venues.pop(venue_id, None)
    sport_total = sum(acc.sports.values())
    sports = {s: w / sport_total for s, w in acc.sports.items()} if sport_total > 0 else {}
    top_venues = sorted(acc.venues.items(), key=lambda kv: kv[1], reverse=True)[:MAX_VENUES]
    strongest = top_venues[0][1] if top_venues else 0.0
    venues = {v: w / strongest for v, w in top_venues} if strongest > 0 else {}

    weekdays: frozenset[int] = frozenset()
    hour = price = None
    if acc.habit_weight >= MIN_HABIT_WEIGHT:
        day_total = sum(acc.weekdays.values())
        weekdays = frozenset(d for d, w in acc.weekdays.items() if w / day_total >= WEEKDAY_SHARE)
        hour = _usual_hour(acc.hours)
        median = _weighted_median(acc.prices)
        price = round(median) if median else None

    return TasteProfile(
        sports=sports,
        venues=venues,
        played_venues=frozenset(played - avoided),
        avoided_venues=frozenset(avoided),
        weekdays=weekdays,
        hour=hour,
        typical_price_cents=price,
        home=_home(acc.coords),
        confidence=min(1.0, acc.total / FULL_CONFIDENCE_SIGNAL),
    )
