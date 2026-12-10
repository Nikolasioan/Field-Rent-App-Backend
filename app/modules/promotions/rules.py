"""Pure pricing rules for promotions (no I/O), so they are easy to reason about and unit test.

A promotion covers a slot when the slot's field, local date, weekday and local start time are inside
what the owner set. How much it takes off:

* percent: that percentage of every covered slot (a code without days or hours covers every slot);
* amount, deal: that amount off each covered slot, never below zero;
* amount, code: that amount off the booking once, never more than the covered slots cost.

A booking gets at most one promotion: the best automatic deal, or the code the player typed when it
is worth at least as much.
"""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from enum import StrEnum
from typing import Protocol
from zoneinfo import ZoneInfo

from app.modules.availability.engine import MIDNIGHT
from app.modules.promotions.models import DiscountType, PromotionKind


class PromotionLike(Protocol):
    @property
    def id(self) -> uuid.UUID: ...
    @property
    def kind(self) -> PromotionKind: ...
    @property
    def discount_type(self) -> DiscountType: ...
    @property
    def discount_value(self) -> int: ...
    @property
    def starts_on(self) -> date: ...
    @property
    def ends_on(self) -> date | None: ...
    @property
    def weekdays(self) -> list[int] | None: ...
    @property
    def start_time(self) -> time | None: ...
    @property
    def end_time(self) -> time | None: ...
    @property
    def field_ids(self) -> list[uuid.UUID] | None: ...
    @property
    def min_minutes(self) -> int | None: ...
    @property
    def is_paused(self) -> bool: ...
    @property
    def ended_at(self) -> datetime | None: ...
    @property
    def max_uses(self) -> int | None: ...


class PromotionState(StrEnum):
    SCHEDULED = "scheduled"  # starts later
    RUNNING = "running"
    PAUSED = "paused"
    USED_UP = "used_up"  # every use taken (a cancellation can give one back)
    ENDED = "ended"  # past its last day, or ended by the owner


@dataclass(frozen=True, slots=True)
class PricedSlot:
    start: datetime  # UTC
    end: datetime
    price_cents: int


def state(promo: PromotionLike, today: date, uses: int) -> PromotionState:
    if promo.ended_at is not None or (promo.ends_on is not None and today > promo.ends_on):
        return PromotionState.ENDED
    if promo.is_paused:
        return PromotionState.PAUSED
    if promo.max_uses is not None and uses >= promo.max_uses:
        return PromotionState.USED_UP
    if today < promo.starts_on:
        return PromotionState.SCHEDULED
    return PromotionState.RUNNING


def _minute(value: time) -> int:
    return value.hour * 60 + value.minute


def in_window(promo: PromotionLike, local_start: datetime) -> bool:
    """The slot starts on one of the promotion's days and inside its hours (end exclusive)."""
    if promo.weekdays and local_start.isoweekday() not in promo.weekdays:
        return False
    if promo.start_time is None or promo.end_time is None:
        return True
    minute = local_start.hour * 60 + local_start.minute
    end = 24 * 60 if promo.end_time == MIDNIGHT else _minute(promo.end_time)
    return _minute(promo.start_time) <= minute < end


def covers(promo: PromotionLike, field_id: uuid.UUID, local_start: datetime) -> bool:
    day = local_start.date()
    return (
        (not promo.field_ids or field_id in promo.field_ids)
        and promo.starts_on <= day
        and (promo.ends_on is None or day <= promo.ends_on)
        and in_window(promo, local_start)
    )


def _percent_off(price: int, percent: int) -> int:
    return min(price, (price * percent + 50) // 100)  # rounded half up, to the cent


def slot_discount(promo: PromotionLike, price_cents: int) -> int:
    """What the promotion takes off one covered slot (for an amount code: its share if alone)."""
    if promo.discount_type == DiscountType.PERCENT:
        return _percent_off(price_cents, promo.discount_value)
    return min(price_cents, promo.discount_value)


def booking_discount(promo: PromotionLike, field_id: uuid.UUID, slots: Sequence[PricedSlot], tz: ZoneInfo) -> int:
    """How much the promotion takes off a booking of these consecutive slots (0: it doesn't apply).
    Only the slot rules: dates, days, hours, fields and the minimum length. Limits and who may use
    it are checked by the caller."""
    if not slots:
        return 0
    minutes = (slots[-1].end - slots[0].start).total_seconds() / 60
    if promo.min_minutes and minutes < promo.min_minutes:
        return 0
    covered = [s for s in slots if covers(promo, field_id, s.start.astimezone(tz))]
    if not covered:
        return 0
    if promo.kind == PromotionKind.CODE and promo.discount_type == DiscountType.AMOUNT:
        return min(promo.discount_value, sum(s.price_cents for s in covered))
    return sum(slot_discount(promo, s.price_cents) for s in covered)


def best(candidates: Iterable[tuple[PromotionLike, int]]) -> tuple[PromotionLike, int] | None:
    """The candidate that saves the most; ties go to the first (the caller orders by age)."""
    chosen: tuple[PromotionLike, int] | None = None
    for promo, discount in candidates:
        if discount > 0 and (chosen is None or discount > chosen[1]):
            chosen = (promo, discount)
    return chosen
