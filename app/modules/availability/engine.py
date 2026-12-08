"""Pure slot-generation logic (no I/O), so it is easy to reason about and unit test."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

MIDNIGHT = time(0, 0)


class WindowLike(Protocol):
    @property
    def start_time(self) -> time | None: ...
    @property
    def end_time(self) -> time | None: ...
    @property
    def slot_minutes(self) -> int: ...
    @property
    def step_minutes(self) -> int: ...
    @property
    def price_cents(self) -> int | None: ...


class RuleLike(WindowLike, Protocol):
    @property
    def weekdays(self) -> list[int]: ...
    @property
    def valid_from(self) -> date | None: ...
    @property
    def valid_until(self) -> date | None: ...
    @property
    def is_active(self) -> bool: ...


class ExceptionLike(WindowLike, Protocol):
    @property
    def date(self) -> date: ...
    @property
    def is_closed(self) -> bool: ...
    @property
    def note(self) -> str | None: ...


@dataclass(frozen=True, slots=True)
class Slot:
    start: datetime  # UTC
    end: datetime  # UTC
    price_cents: int


@dataclass(frozen=True, slots=True)
class DaySchedule:
    slots: list[Slot]
    closed: bool  # explicitly closed by an exception
    note: str | None


def window_minutes(start: time, end: time) -> int:
    """Length of a same-day window; an end of 00:00 means midnight at the end of the day."""
    start_min = start.hour * 60 + start.minute
    end_min = 24 * 60 if end == MIDNIGHT else end.hour * 60 + end.minute
    return end_min - start_min


def windows_overlap(a_start: time, a_end: time, b_start: time, b_end: time) -> bool:
    def bounds(s: time, e: time) -> tuple[int, int]:
        start = s.hour * 60 + s.minute
        return start, start + window_minutes(s, e)

    a0, a1 = bounds(a_start, a_end)
    b0, b1 = bounds(b_start, b_end)
    return a0 < b1 and b0 < a1


def rule_applies(rule: RuleLike, day: date) -> bool:
    return (
        rule.is_active
        and day.isoweekday() in rule.weekdays
        and (rule.valid_from is None or day >= rule.valid_from)
        and (rule.valid_until is None or day <= rule.valid_until)
    )


def _window_slots(day: date, tz: ZoneInfo, window: WindowLike, default_price: int) -> Iterable[Slot]:
    assert window.start_time is not None and window.end_time is not None
    day_start = datetime.combine(day, MIDNIGHT)
    offset = window.start_time.hour * 60 + window.start_time.minute
    end_offset = offset + window_minutes(window.start_time, window.end_time)
    price = window.price_cents if window.price_cents is not None else default_price
    t = offset
    while t + window.slot_minutes <= end_offset:
        local_start = (day_start + timedelta(minutes=t)).replace(tzinfo=tz)
        local_end = (day_start + timedelta(minutes=t + window.slot_minutes)).replace(tzinfo=tz)
        start, end = local_start.astimezone(UTC), local_end.astimezone(UTC)
        # Skip slots that fall into a DST gap/overlap and therefore don't have their nominal length.
        if end - start == timedelta(minutes=window.slot_minutes):
            yield Slot(start=start, end=end, price_cents=price)
        t += window.step_minutes


def day_schedule(
    day: date,
    tz: ZoneInfo,
    rules: Sequence[RuleLike],
    exceptions: Sequence[ExceptionLike],
    default_price: int,
) -> DaySchedule:
    """All slots a field offers on a local calendar day, ignoring existing bookings.

    Exceptions for the day replace the weekly rules entirely: a closed exception means no slots,
    open exceptions define that day's custom windows.
    """
    day_exceptions = [e for e in exceptions if e.date == day]
    note = next((e.note for e in day_exceptions if e.note), None)
    if any(e.is_closed for e in day_exceptions):
        return DaySchedule(slots=[], closed=True, note=note)
    windows: Sequence[WindowLike] = day_exceptions or [r for r in rules if rule_applies(r, day)]

    by_start: dict[datetime, Slot] = {}
    for window in windows:
        for slot in _window_slots(day, tz, window, default_price):
            by_start.setdefault(slot.start, slot)
    return DaySchedule(slots=sorted(by_start.values(), key=lambda s: s.start), closed=False, note=note)


def overlaps(slot: Slot, ranges: Iterable[tuple[datetime, datetime]]) -> bool:
    return any(slot.start < end and start < slot.end for start, end in ranges)


def find_slot_chain(slots: Sequence[Slot], start: datetime, count: int) -> list[Slot] | None:
    """Consecutive slots (each starting where the previous ended) beginning at `start`."""
    by_start = {s.start: s for s in slots}
    chain: list[Slot] = []
    cursor = start
    for _ in range(count):
        slot = by_start.get(cursor)
        if slot is None:
            return None
        chain.append(slot)
        cursor = slot.end
    return chain
