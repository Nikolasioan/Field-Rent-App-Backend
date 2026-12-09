"""Fixture generation. Pure functions over team ids, so every format is unit-testable without a database."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

GROUP_LABELS = "ABCDEFGH"


@dataclass
class Fixture:
    round: int
    home: uuid.UUID
    away: uuid.UUID


@dataclass
class BracketSlot:
    """One knockout match. Teams can be unknown (None) until earlier rounds are played."""

    id: uuid.UUID
    round: int
    index: int  # position inside its round, top to bottom
    home: uuid.UUID | None = None
    away: uuid.UUID | None = None
    next_id: uuid.UUID | None = None
    next_slot: str | None = None  # "home" | "away"


def round_robin(teams: Sequence[uuid.UUID], legs: int = 1) -> list[Fixture]:
    """Circle (Berger) method: every team meets every other once per leg; odd counts get a bye each round.

    Home and away alternate as evenly as possible, and the second leg mirrors the first.
    """
    if len(teams) < 2:
        return []
    slots: list[uuid.UUID | None] = list(teams)
    if len(slots) % 2:
        slots.append(None)  # bye
    n = len(slots)
    first_leg: list[list[tuple[uuid.UUID, uuid.UUID]]] = []
    for r in range(n - 1):
        matches = []
        for i in range(n // 2):
            home, away = slots[i], slots[n - 1 - i]
            # The pivot (index 0) alternates every round, the rest alternate by table position.
            if (i == 0 and r % 2 == 1) or (i > 0 and i % 2 == 1):
                home, away = away, home
            if home is not None and away is not None:
                matches.append((home, away))
        first_leg.append(matches)
        slots = [slots[0], slots[-1], *slots[1:-1]]

    fixtures = [Fixture(r + 1, h, a) for r, matches in enumerate(first_leg) for h, a in matches]
    if legs == 2:
        offset = len(first_leg)
        fixtures += [Fixture(offset + r + 1, a, h) for r, matches in enumerate(first_leg) for h, a in matches]
    return fixtures


def seed_positions(size: int) -> list[int]:
    """Standard bracket order (1-based seeds) so the top seeds can only meet late: 8 -> 1,8,4,5,2,7,3,6."""
    order = [1]
    while len(order) < size:
        mirror = len(order) * 2 + 1
        order = [x for seed in order for x in (seed, mirror - seed)]
    return order


def bracket_size(team_count: int) -> int:
    size = 2
    while size < team_count:
        size *= 2
    return size


def standard_lineup(seeded: Sequence[uuid.UUID]) -> list[uuid.UUID | None]:
    """First-round lineup (pairs of consecutive entries) from teams in seed order; None is a bye."""
    positions = seed_positions(bracket_size(len(seeded)))
    return [seeded[s - 1] if s <= len(seeded) else None for s in positions]


def knockout(lineup: Sequence[uuid.UUID | None]) -> list[BracketSlot]:
    """Single-elimination bracket from a first-round lineup (see standard_lineup).

    A first-round pair with a bye creates no match: the present team goes straight to round two.
    """
    if sum(team is not None for team in lineup) < 2:
        return []
    rounds: list[list[BracketSlot]] = []
    count = len(lineup) // 2
    round_no = 1
    while count >= 1:
        rounds.append([BracketSlot(id=uuid.uuid4(), round=round_no, index=i) for i in range(count)])
        count //= 2
        round_no += 1
    for current, following in pairwise(rounds):
        for slot in current:
            slot.next_id = following[slot.index // 2].id
            slot.next_slot = "home" if slot.index % 2 == 0 else "away"

    result: list[BracketSlot] = []
    for slot in rounds[0]:
        home, away = lineup[slot.index * 2], lineup[slot.index * 2 + 1]
        if home is not None and away is not None:
            slot.home, slot.away = home, away
            result.append(slot)
        else:
            parent = rounds[1][slot.index // 2]
            setattr(parent, slot.next_slot or "home", home or away)
    for later in rounds[1:]:
        result.extend(later)
    return result


def assign_groups(seeded: Sequence[uuid.UUID], groups: int) -> dict[uuid.UUID, str]:
    """Snake draft by seed (A B C D D C B A …) so every group gets an even mix of strong and weak teams."""
    labels: dict[uuid.UUID, str] = {}
    for i, team in enumerate(seeded):
        row, col = divmod(i, groups)
        labels[team] = GROUP_LABELS[col if row % 2 == 0 else groups - 1 - col]
    return labels


def knockout_seeding(qualifiers: Sequence[tuple[uuid.UUID, str]]) -> list[uuid.UUID | None]:
    """First-round lineup for group qualifiers that keeps teams of the same group apart.

    `qualifiers` must be ranked best first (all group winners, then all runners-up…). The standard
    lineup is used, then a first-round tie between teams of one group swaps its lower team with the
    nearest tie where the swap leaves both pairings valid.
    """
    group = dict(qualifiers)
    lineup = standard_lineup([team for team, _ in qualifiers])

    def clash(i: int) -> bool:
        a, b = lineup[2 * i], lineup[2 * i + 1]
        return a is not None and b is not None and group[a] == group[b]

    ties = len(lineup) // 2
    for i in range(ties):
        if not clash(i):
            continue
        for j in sorted(range(ties), key=lambda k: (abs(k - i), k)):
            if j == i or lineup[2 * j + 1] is None:
                continue
            lineup[2 * i + 1], lineup[2 * j + 1] = lineup[2 * j + 1], lineup[2 * i + 1]
            if not clash(i) and not clash(j):
                break
            lineup[2 * i + 1], lineup[2 * j + 1] = lineup[2 * j + 1], lineup[2 * i + 1]
    return lineup
