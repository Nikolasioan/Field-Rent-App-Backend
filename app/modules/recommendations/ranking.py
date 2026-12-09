"""The "Recommended" order: one score per venue, computed by the database so it pages correctly.

score = general quality and popularity                       (everyone, also guests)
      + closeness to the person                              (when a location is known)
      + confidence x (sport, venue, usual-times, price fit)  (learned from the person's activity)
      - venues the person rated badly

Every factor is between 0 and 1, so the weights below read as their relative importance. Personal
factors are scaled by the profile's confidence: a new account starts with the general ranking and
moves to a personal one as it books, favourites and browses.
"""

from dataclasses import dataclass
from datetime import time, timedelta
from typing import Any

from sqlalchemy import ARRAY, Float, Select, SmallInteger, any_, case, cast, exists, func, literal, or_, select
from sqlalchemy.sql.elements import ColumnElement

from app.core.time import utcnow
from app.modules.availability.models import AvailabilityRule
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.companies.models import Company
from app.modules.fields.models import Field, Sport
from app.modules.recommendations.profile import TasteProfile
from app.modules.recommendations.schemas import RecommendationOut, RecommendationReason

# Relative importance of each factor.
QUALITY = 0.30
POPULARITY = 0.15
PROXIMITY_LIVE = 0.35  # the person shared where they are right now
PROXIMITY_HOME = 0.20  # where they usually play, learned from bookings
SPORT = 0.45
VENUE = 0.30
USUAL_TIMES = 0.10
PRICE = 0.10
AVOIDED = -2.0

# Distance at which closeness counts half: 1 / (1 + d / ref).
LIVE_REFERENCE_KM = 5.0
HOME_REFERENCE_KM = 8.0
# Bayesian rating: a venue with few reviews is pulled towards an ordinary 3.5 stars.
PRIOR_RATING, PRIOR_REVIEWS = 3.5, 5
# Confirmed bookings in the popularity window at which popularity counts half.
POPULARITY_HALF = 20
POPULARITY_PAST, POPULARITY_AHEAD = timedelta(days=30), timedelta(days=14)
# Price ratio (either way) at which the price no longer fits at all.
PRICE_TOLERANCE = 3.0


@dataclass(frozen=True)
class Origin:
    latitude: float
    longitude: float
    live: bool  # True: the device's location; False: where the person usually plays

    @property
    def weight(self) -> float:
        return PROXIMITY_LIVE if self.live else PROXIMITY_HOME

    @property
    def reference_km(self) -> float:
        return LIVE_REFERENCE_KM if self.live else HOME_REFERENCE_KM


def _quality() -> ColumnElement[Any]:
    bayesian = (Company.rating_avg * Company.rating_count + PRIOR_RATING * PRIOR_REVIEWS) / (
        Company.rating_count + PRIOR_REVIEWS
    )
    return cast(bayesian, Float) / 5.0


def _popularity_subquery() -> Any:
    now = utcnow()
    return (
        select(Booking.company_id.label("company_id"), func.count().label("bookings"))
        .where(
            Booking.status == BookingStatus.CONFIRMED,
            Booking.start_at >= now - POPULARITY_PAST,
            Booking.start_at < now + POPULARITY_AHEAD,
        )
        .group_by(Booking.company_id)
        .subquery("recent_bookings")
    )


def _sport_match(profile: TasteProfile, sports: Any) -> ColumnElement[Any]:
    if not profile.sports:
        return literal(0.0)
    terms = [case((any_(sports) == sport, share), else_=0.0) for sport, share in profile.sports.items()]
    return func.least(1.0, sum(terms[1:], terms[0]))


def _venue_affinity(profile: TasteProfile) -> ColumnElement[Any]:
    if not profile.venues:
        return literal(0.0)
    return case({venue_id: weight for venue_id, weight in profile.venues.items()}, value=Company.id, else_=0.0)


def _usual_times(profile: TasteProfile) -> ColumnElement[Any]:
    """1 when one of the venue's active fields opens on the person's usual days at their usual hour."""
    if not profile.weekdays and profile.hour is None:
        return literal(0.0)
    today = utcnow().date()
    conditions: list[ColumnElement[bool]] = [
        Field.company_id == Company.id,
        Field.is_active.is_(True),
        AvailabilityRule.is_active.is_(True),
        or_(AvailabilityRule.valid_until.is_(None), AvailabilityRule.valid_until >= today),
    ]
    if profile.weekdays:
        conditions.append(AvailabilityRule.weekdays.overlap(cast(sorted(profile.weekdays), ARRAY(SmallInteger))))
    if profile.hour is not None:
        start = time(profile.hour)
        conditions.append(AvailabilityRule.start_time <= start)
        # An end of 00:00 means midnight, the end of the day.
        conditions.append(or_(AvailabilityRule.end_time > start, AvailabilityRule.end_time == time(0)))
    opens = exists(
        select(literal(1))
        .select_from(AvailabilityRule)
        .join(Field, Field.id == AvailabilityRule.field_id)
        .where(*conditions)
    ).correlate(Company)
    return case((opens, 1.0), else_=0.0)


def _price_fit(profile: TasteProfile, min_price: Any) -> ColumnElement[Any]:
    if profile.typical_price_cents is None:
        return literal(0.0)
    ratio = cast(func.greatest(min_price, 1), Float) / float(profile.typical_price_cents)
    fit = 1.0 - func.least(1.0, func.abs(func.ln(ratio)) / func.ln(PRICE_TOLERANCE))
    return func.coalesce(fit, 0.5)


def _avoided(profile: TasteProfile) -> ColumnElement[Any]:
    if not profile.avoided_venues:
        return literal(0.0)
    return case((Company.id.in_(profile.avoided_venues), 1.0), else_=0.0)


@dataclass(frozen=True)
class Ranking:
    """The score and its factors, added to a venue search."""

    profile: TasteProfile
    origin: Origin | None

    def apply(self, stmt: Select[Any], *, sports: Any, min_price: Any, distance: Any) -> tuple[Select[Any], Any]:
        """Adds the factor columns (labelled ``rec_*``) to the select and returns it with the score."""
        popular = _popularity_subquery()
        bookings = func.coalesce(popular.c.bookings, 0)
        proximity: ColumnElement[Any] = literal(0.0)
        if self.origin is not None:
            proximity = func.coalesce(1.0 / (1.0 + distance / self.origin.reference_km), 0.0)
        factors: dict[str, ColumnElement[Any]] = {
            "quality": _quality(),
            "popularity": cast(bookings, Float) / (bookings + POPULARITY_HALF),
            "proximity": proximity,
            "sport": _sport_match(self.profile, sports),
            "venue": _venue_affinity(self.profile),
            "times": _usual_times(self.profile),
            "price": _price_fit(self.profile, min_price),
            "avoided": _avoided(self.profile),
        }
        c = self.profile.confidence
        weights = {
            "quality": QUALITY,
            "popularity": POPULARITY,
            "proximity": self.origin.weight if self.origin else 0.0,
            "sport": SPORT * c,
            "venue": VENUE * c,
            "times": USUAL_TIMES * c,
            "price": PRICE * c,
            "avoided": AVOIDED,
        }
        score = sum((factors[k] * weights[k] for k in factors if weights[k] != 0), literal(0.0))
        stmt = stmt.outerjoin(popular, popular.c.company_id == Company.id).add_columns(
            *(factor.label(f"rec_{name}") for name, factor in factors.items())
        )
        return stmt, score

    def reason(
        self, company: Company, sports: list[Sport], factors: dict[str, float], *, sport_filter: Sport | None
    ) -> RecommendationOut | None:
        """The strongest understandable reason for a venue's place in the list, if there is one."""
        if company.id in self.profile.played_venues:  # the most familiar reason wins outright
            return RecommendationOut(reason=RecommendationReason.PLAYED_HERE)
        c = self.profile.confidence
        candidates: list[tuple[float, RecommendationOut]] = []
        top_sport = self.profile.top_sport(sports)
        if top_sport is not None and top_sport != sport_filter and self.profile.sports[top_sport] >= 0.2:
            candidates.append(
                (
                    SPORT * c * factors["sport"],
                    RecommendationOut(reason=RecommendationReason.YOUR_SPORT, sport=top_sport),
                )
            )
        if factors["times"] > 0:
            candidates.append((USUAL_TIMES * c * 1.5, RecommendationOut(reason=RecommendationReason.YOUR_TIMES)))
        if self.origin is not None and factors["proximity"] >= 0.5:
            candidates.append(
                (self.origin.weight * factors["proximity"], RecommendationOut(reason=RecommendationReason.NEARBY))
            )
        if float(company.rating_avg) >= 4.5 and company.rating_count >= 5:
            candidates.append((QUALITY * factors["quality"], RecommendationOut(reason=RecommendationReason.TOP_RATED)))
        if factors["popularity"] >= 0.5:
            candidates.append(
                (POPULARITY * factors["popularity"], RecommendationOut(reason=RecommendationReason.POPULAR))
            )
        candidates = [item for item in candidates if item[0] > 0]
        return max(candidates, key=lambda item: item[0])[1] if candidates else None
