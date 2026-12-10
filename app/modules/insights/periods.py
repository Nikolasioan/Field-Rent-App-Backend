"""Calendar periods for the owner dashboard, in the venue's time zone.

A period is a calendar week (Monday first), month, quarter or year. While a period is still
running, it's compared with the same stretch of the previous period ("December 1–10 vs November
1–10"), so a half-finished month is never compared with a whole one.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo


class Period(StrEnum):
    WEEK = "week"
    MONTH = "month"
    QUARTER = "quarter"
    YEAR = "year"


class Granularity(StrEnum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"


@dataclass(frozen=True, slots=True)
class DayRange:
    start: date
    end: date  # exclusive

    def to_utc(self, tz: ZoneInfo) -> tuple[datetime, datetime]:
        return local_midnight(self.start, tz), local_midnight(self.end, tz)


def local_midnight(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, datetime.min.time(), tzinfo=tz).astimezone(UTC)


def _add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def period_range(period: Period, anchor: date) -> DayRange:
    match period:
        case Period.WEEK:
            start = anchor - timedelta(days=anchor.weekday())
            return DayRange(start, start + timedelta(days=7))
        case Period.MONTH:
            start = anchor.replace(day=1)
            return DayRange(start, _add_months(start, 1))
        case Period.QUARTER:
            start = date(anchor.year, (anchor.month - 1) // 3 * 3 + 1, 1)
            return DayRange(start, _add_months(start, 3))
        case Period.YEAR:
            return DayRange(date(anchor.year, 1, 1), date(anchor.year + 1, 1, 1))


def previous_range(period: Period, current: DayRange) -> DayRange:
    return period_range(period, current.start - timedelta(days=1))


def granularity(period: Period) -> Granularity:
    return {
        Period.WEEK: Granularity.DAY,
        Period.MONTH: Granularity.DAY,
        Period.QUARTER: Granularity.WEEK,
        Period.YEAR: Granularity.MONTH,
    }[period]


def buckets(period: Period, current: DayRange) -> list[DayRange]:
    """The chart's bars: days of a week or month, weeks of a quarter, months of a year."""
    result: list[DayRange] = []
    cursor = current.start
    while cursor < current.end:
        match granularity(period):
            case Granularity.DAY:
                nxt = cursor + timedelta(days=1)
            case Granularity.WEEK:
                nxt = cursor + timedelta(days=7 - cursor.weekday())
            case Granularity.MONTH:
                nxt = _add_months(cursor, 1)
        nxt = min(nxt, current.end)
        result.append(DayRange(cursor, nxt))
        cursor = nxt
    return result
