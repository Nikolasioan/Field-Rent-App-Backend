"""How much time the fields offered, from their opening hours, to measure how full they were.

Offered time is the union of a day's slots, so fields whose slots overlap (a 90' slot every 30')
aren't counted two or three times.
"""

import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.availability.engine import day_schedule
from app.modules.availability.service import load_schedule_inputs
from app.modules.fields.models import Field

Interval = tuple[datetime, datetime]


def merge(intervals: Iterable[Interval]) -> list[Interval]:
    merged: list[Interval] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def clipped_minutes(intervals: Iterable[Interval], start: datetime, end: datetime) -> float:
    total = 0.0
    for a, b in intervals:
        lo, hi = max(a, start), min(b, end)
        if hi > lo:
            total += (hi - lo).total_seconds() / 60
    return total


async def offered_intervals(
    session: AsyncSession, fields: Sequence[Field], tz: ZoneInfo, first_day: date, last_day: date
) -> dict[uuid.UUID, list[Interval]]:
    """Each field's open time (UTC intervals) for the local days first_day..last_day inclusive."""
    result: dict[uuid.UUID, list[Interval]] = {}
    days = (last_day - first_day).days + 1
    for field in fields:
        rules, exceptions = await load_schedule_inputs(session, field.id, first_day, last_day)
        slots: list[Interval] = []
        if rules or exceptions:
            for offset in range(days):
                schedule = day_schedule(first_day + timedelta(days=offset), tz, rules, exceptions, 0)
                slots.extend((s.start, s.end) for s in schedule.slots)
        result[field.id] = merge(slots)
    return result


def split_by_local_hour(start: datetime, end: datetime, tz: ZoneInfo) -> Iterable[tuple[int, int, float]]:
    """(ISO weekday, local hour, minutes) pieces of an interval."""
    cursor = start
    while cursor < end:
        local = cursor.astimezone(tz)
        hour_start = local.replace(minute=0, second=0, microsecond=0).astimezone(UTC)
        boundary = min(hour_start + timedelta(hours=1), end)
        yield local.isoweekday(), local.hour, (boundary - cursor).total_seconds() / 60
        cursor = boundary


def hour_grid(
    intervals: Iterable[Interval], start: datetime, end: datetime, tz: ZoneInfo
) -> dict[tuple[int, int], float]:
    """Minutes per (weekday, hour) cell, for the parts of the intervals inside start..end."""
    grid: dict[tuple[int, int], float] = defaultdict(float)
    for a, b in intervals:
        lo, hi = max(a, start), min(b, end)
        for weekday, hour, minutes in split_by_local_hour(lo, hi, tz):
            grid[(weekday, hour)] += minutes
    return grid
