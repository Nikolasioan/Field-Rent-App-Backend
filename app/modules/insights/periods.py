"""Calendar periods for the owner dashboard, in the venue's time zone.

A period is a calendar week (Monday first), month, quarter or year, or a custom range of days the
owner picks. While a period is still running, it's compared with the same stretch of the previous
period ("December 1–10 vs November 1–10"), so a half-finished month is never compared with a whole
one. A custom range is compared with the same number of days just before it.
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
    CUSTOM = "custom"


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


MAX_CUSTOM_DAYS = 366  # a year at most: the longest calendar period too
# A custom range's chart shows days up to two months, weeks up to about half a year, months beyond.
_DAILY_UP_TO = 62
_WEEKLY_UP_TO = 190


def custom_range(first: date, last: date) -> DayRange:
    """The days from `first` to `last`, both included."""
    return DayRange(first, last + timedelta(days=1))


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
        case Period.CUSTOM:
            raise ValueError("A custom period has no calendar range: use custom_range")


def previous_range(period: Period, current: DayRange) -> DayRange:
    if period == Period.CUSTOM:
        return DayRange(current.start - (current.end - current.start), current.start)
    return period_range(period, current.start - timedelta(days=1))


def granularity(period: Period, current: DayRange) -> Granularity:
    match period:
        case Period.WEEK | Period.MONTH:
            return Granularity.DAY
        case Period.QUARTER:
            return Granularity.WEEK
        case Period.YEAR:
            return Granularity.MONTH
        case Period.CUSTOM:
            days = (current.end - current.start).days
            if days <= _DAILY_UP_TO:
                return Granularity.DAY
            return Granularity.WEEK if days <= _WEEKLY_UP_TO else Granularity.MONTH


def buckets(period: Period, current: DayRange) -> list[DayRange]:
    """The chart's bars: days of a week or month, weeks of a quarter, months of a year. A custom
    range's first and last bars may be part weeks or months."""
    result: list[DayRange] = []
    cursor = current.start
    step = granularity(period, current)
    while cursor < current.end:
        match step:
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
