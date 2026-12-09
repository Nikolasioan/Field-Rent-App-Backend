"""When a notification may be delivered: quiet hours, a daytime window for low-priority messages,
and per-person caps. Pure functions, so the rules are easy to test and reason about."""

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.modules.notifications.catalog import Spec, Urgency

# Low-priority messages (review prompts, fixture lists) only arrive at a civilised hour.
DAYTIME_START = time(9, 0)
DAYTIME_END = time(21, 0)
DEFAULT_TIMEZONE = "Europe/Athens"


@dataclass(frozen=True)
class QuietHours:
    enabled: bool
    start: time
    end: time


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or DEFAULT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TIMEZONE)


def _inside(t: time, start: time, end: time) -> bool:
    """Is t in [start, end)? Windows may wrap past midnight (23:00–08:00)."""
    if start == end:
        return False
    if start < end:
        return start <= t < end
    return t >= start or t < end


def _next_at(local: datetime, at: time) -> datetime:
    """The next local moment (strictly after now unless exactly now) whose wall clock reads `at`."""
    candidate = datetime.combine(local.date(), at, tzinfo=local.tzinfo)
    if candidate <= local:
        candidate = datetime.combine(local.date() + timedelta(days=1), at, tzinfo=local.tzinfo)
    return candidate


def next_delivery_time(now: datetime, spec: Spec, quiet: QuietHours, tz: ZoneInfo) -> datetime:
    """`now` if the notification may go out now, otherwise the earliest moment it may (UTC)."""
    if spec.urgency is Urgency.CRITICAL:
        return now
    local = now.astimezone(tz)
    for _ in range(4):  # each step moves forward to a boundary; two windows settle within a few steps
        moved = False
        if quiet.enabled and not spec.ignores_quiet_hours and _inside(local.time(), quiet.start, quiet.end):
            local, moved = _next_at(local, quiet.end), True
        if spec.urgency is Urgency.LOW and not _inside(local.time(), DAYTIME_START, DAYTIME_END):
            local, moved = _next_at(local, DAYTIME_START), True
        if not moved:
            break
    return local.astimezone(UTC)
