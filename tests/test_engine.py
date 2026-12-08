"""Unit tests for the pure slot engine."""

from dataclasses import dataclass, field
from datetime import UTC, date, time, timedelta
from zoneinfo import ZoneInfo

from app.modules.availability.engine import day_schedule, find_slot_chain, windows_overlap

TZ = ZoneInfo("Europe/Athens")


@dataclass
class Rule:
    weekdays: list[int]
    start_time: time
    end_time: time
    slot_minutes: int = 60
    step_minutes: int = 60
    price_cents: int | None = None
    valid_from: date | None = None
    valid_until: date | None = None
    is_active: bool = True


@dataclass
class Exc:
    date: date
    is_closed: bool = False
    start_time: time | None = None
    end_time: time | None = None
    slot_minutes: int = 60
    step_minutes: int = 60
    price_cents: int | None = None
    note: str | None = None
    extra: dict = field(default_factory=dict)


MONDAY = date(2027, 3, 1)  # a Monday


def test_back_to_back_slots_with_rule_price():
    rule = Rule(weekdays=[1], start_time=time(18), end_time=time(21), price_cents=5000)
    slots = day_schedule(MONDAY, TZ, [rule], [], default_price=3000).slots
    assert [s.start.astimezone(TZ).hour for s in slots] == [18, 19, 20]
    assert all(s.price_cents == 5000 for s in slots)
    assert slots[0].start.tzinfo == UTC


def test_rule_not_applied_on_other_weekday_or_outside_validity():
    rule = Rule(weekdays=[2], start_time=time(18), end_time=time(21))
    assert day_schedule(MONDAY, TZ, [rule], [], 3000).slots == []
    seasonal = Rule(weekdays=[1], start_time=time(18), end_time=time(21), valid_from=MONDAY + timedelta(days=1))
    assert day_schedule(MONDAY, TZ, [seasonal], [], 3000).slots == []


def test_custom_step_creates_overlapping_starts():
    rule = Rule(weekdays=[1], start_time=time(9), end_time=time(12), slot_minutes=90, step_minutes=30)
    slots = day_schedule(MONDAY, TZ, [rule], [], 3000).slots
    starts = [s.start.astimezone(TZ).strftime("%H:%M") for s in slots]
    assert starts == ["09:00", "09:30", "10:00", "10:30"]


def test_window_until_midnight():
    rule = Rule(weekdays=[1], start_time=time(22), end_time=time(0))
    slots = day_schedule(MONDAY, TZ, [rule], [], 3000).slots
    assert len(slots) == 2
    assert slots[-1].end.astimezone(TZ).date() == MONDAY + timedelta(days=1)


def test_closed_exception_wins_and_custom_exception_replaces_rules():
    rule = Rule(weekdays=[1], start_time=time(18), end_time=time(21))
    closed = Exc(date=MONDAY, is_closed=True, note="Holiday")
    schedule = day_schedule(MONDAY, TZ, [rule], [closed], 3000)
    assert schedule.closed and schedule.slots == [] and schedule.note == "Holiday"

    custom = Exc(date=MONDAY, start_time=time(10), end_time=time(12), price_cents=1000)
    slots = day_schedule(MONDAY, TZ, [rule], [custom], 3000).slots
    assert [s.start.astimezone(TZ).hour for s in slots] == [10, 11]
    assert slots[0].price_cents == 1000


def test_dst_spring_forward_skips_nonexistent_hour():
    dst_day = date(2027, 3, 28)  # Europe/Athens jumps 03:00 -> 04:00
    rule = Rule(weekdays=[dst_day.isoweekday()], start_time=time(1), end_time=time(6))
    slots = day_schedule(dst_day, TZ, [rule], [], 3000).slots
    assert all(s.end - s.start == timedelta(hours=1) for s in slots)
    assert len(slots) < 5


def test_slot_chain_and_overlap_helpers():
    rule = Rule(weekdays=[1], start_time=time(18), end_time=time(21))
    slots = day_schedule(MONDAY, TZ, [rule], [], 3000).slots
    assert find_slot_chain(slots, slots[0].start, 3) == slots
    assert find_slot_chain(slots, slots[1].start, 3) is None
    assert windows_overlap(time(18), time(20), time(19), time(21))
    assert not windows_overlap(time(18), time(20), time(20), time(0))
