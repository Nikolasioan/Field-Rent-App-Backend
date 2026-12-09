"""Pure tests of fixture generation and the sport rules (no HTTP)."""

import uuid
from collections import Counter

import pytest

from app.core.errors import ValidationFailed
from app.modules.fields.models import Sport
from app.modules.leagues import scheduling
from app.modules.leagues.rules import get_rules
from app.modules.leagues.rules.base import MatchContext, SideResult
from app.modules.leagues.schemas import ResultIn, Side


def ids(n: int) -> list[uuid.UUID]:
    return [uuid.uuid4() for _ in range(n)]


@pytest.mark.parametrize("n", [2, 3, 4, 5, 8, 11])
def test_round_robin_everyone_meets_once_per_leg(n: int) -> None:
    teams = ids(n)
    for legs in (1, 2):
        fixtures = scheduling.round_robin(teams, legs)
        pairs = Counter(frozenset((f.home, f.away)) for f in fixtures)
        assert len(pairs) == n * (n - 1) // 2
        assert set(pairs.values()) == {legs}
        # Nobody plays twice in a round.
        for r in {f.round for f in fixtures}:
            playing = [t for f in fixtures if f.round == r for t in (f.home, f.away)]
            assert len(playing) == len(set(playing))
        rounds = (n - 1 if n % 2 == 0 else n) * legs
        assert max(f.round for f in fixtures) == rounds


def test_round_robin_home_and_away_is_balanced() -> None:
    teams = ids(8)
    fixtures = scheduling.round_robin(teams, 1)
    homes = Counter(f.home for f in fixtures)
    assert all(3 <= homes[t] <= 4 for t in teams)
    second = scheduling.round_robin(teams, 2)
    homes2 = Counter(f.home for f in second)
    assert all(homes2[t] == 7 for t in teams)


def test_seed_positions() -> None:
    assert scheduling.seed_positions(8) == [1, 8, 4, 5, 2, 7, 3, 6]


def test_knockout_with_byes_sends_top_seeds_to_round_two() -> None:
    teams = ids(6)
    slots = scheduling.knockout(scheduling.standard_lineup(teams))
    first = [s for s in slots if s.round == 1]
    second = [s for s in slots if s.round == 2]
    assert len(first) == 2 and len(second) == 2 and len(slots) == 5
    assert {second[0].home, second[1].home} == {teams[0], teams[1]}
    by_id = {s.id: s for s in slots}
    for slot in first:
        parent = by_id[slot.next_id]  # type: ignore[index]
        assert getattr(parent, slot.next_slot or "") is None  # waits for the winner


def test_groups_snake_draft() -> None:
    teams = ids(8)
    labels = scheduling.assign_groups(teams, 2)
    assert [labels[t] for t in teams] == ["A", "B", "B", "A", "A", "B", "B", "A"]


def test_knockout_seeding_keeps_group_mates_apart() -> None:
    a1, b1, c1, d1, a2, b2, c2, d2 = ids(8)
    qualifiers = [(a1, "A"), (b1, "B"), (c1, "C"), (d1, "D"), (a2, "A"), (b2, "B"), (c2, "C"), (d2, "D")]
    group = dict(qualifiers)
    lineup = scheduling.knockout_seeding(qualifiers)
    for i in range(0, len(lineup), 2):
        assert group[lineup[i]] != group[lineup[i + 1]]  # type: ignore[index]


# ---------------------------------------------------------------- rules


def ctx(knockout: bool = False) -> MatchContext:
    return MatchContext(uuid.uuid4(), uuid.uuid4(), frozenset(), frozenset(), knockout)


def evaluate(sport: Sport, knockout: bool = False, settings: dict | None = None, **body: object):  # type: ignore[no-untyped-def]
    rules = get_rules(sport)
    return rules.evaluate(rules.parse_settings(settings or {}), ResultIn.model_validate(body), ctx(knockout))


def sets(*scores: tuple[int, int]) -> list[dict[str, int]]:
    return [{"home": h, "away": a} for h, a in scores]


def test_football_knockout_draw_needs_penalties() -> None:
    with pytest.raises(ValidationFailed):
        evaluate(Sport.FOOTBALL, knockout=True, home_score=1, away_score=1)
    outcome = evaluate(Sport.FOOTBALL, knockout=True, home_score=1, away_score=1, penalties={"home": 3, "away": 4})
    assert outcome.winner is Side.AWAY and outcome.detail["penalties"] == {"home": 3, "away": 4}
    with pytest.raises(ValidationFailed):  # no shoot-out in the league stage
        evaluate(Sport.FOOTBALL, home_score=1, away_score=1, penalties={"home": 3, "away": 4})


@pytest.mark.parametrize(
    ("periods", "ok"),
    [
        ([(20, 18), (20, 18), (20, 18), (20, 18)], True),
        ([(20, 20), (20, 20), (20, 20), (20, 20)], False),  # tie
        ([(20, 20), (20, 20), (20, 20), (20, 20), (10, 8)], True),  # overtime
        ([(20, 18), (20, 18), (20, 18), (20, 18), (10, 8)], False),  # overtime without a tie
        ([(20, 18), (20, 18), (20, 18)], False),  # missing a quarter
    ],
)
def test_basketball_periods(periods: list[tuple[int, int]], ok: bool) -> None:
    body = {"periods": sets(*periods)}
    if ok:
        outcome = evaluate(Sport.BASKETBALL, **body)
        assert outcome.home_score == sum(h for h, _ in periods)
    else:
        with pytest.raises(ValidationFailed):
            evaluate(Sport.BASKETBALL, **body)


@pytest.mark.parametrize(
    ("score", "ok"),
    [
        ([(25, 20), (25, 23), (25, 10)], True),
        ([(25, 24), (25, 20), (25, 20)], False),  # no two-point lead
        ([(27, 25), (30, 28), (25, 23)], True),  # extended sets
        ([(28, 25), (25, 20), (25, 20)], False),  # extended set must end two apart
        ([(25, 20), (25, 20), (25, 20), (25, 20)], False),  # played after the match was over
        ([(25, 20), (20, 25), (25, 20), (20, 25), (15, 13)], True),  # tie-break to 15
        ([(25, 20), (20, 25), (25, 20), (20, 25), (25, 20)], False),  # the tie-break goes to 15
        ([(25, 20), (25, 20)], False),  # unfinished
    ],
)
def test_volleyball_sets(score: list[tuple[int, int]], ok: bool) -> None:
    if ok:
        evaluate(Sport.VOLLEYBALL, sets=sets(*score))
    else:
        with pytest.raises(ValidationFailed):
            evaluate(Sport.VOLLEYBALL, sets=sets(*score))


def test_volleyball_table_points() -> None:
    rules = get_rules(Sport.VOLLEYBALL)
    settings = rules.parse_settings({})
    detail: dict[str, object] = {}
    assert rules.match_points(settings, SideResult(3, 0, detail, Side.HOME)) == 3
    assert rules.match_points(settings, SideResult(3, 1, detail, Side.HOME)) == 3
    assert rules.match_points(settings, SideResult(3, 2, detail, Side.HOME)) == 2
    assert rules.match_points(settings, SideResult(2, 3, detail, Side.HOME)) == 1
    assert rules.match_points(settings, SideResult(1, 3, detail, Side.HOME)) == 0


@pytest.mark.parametrize(
    ("score", "settings", "ok"),
    [
        ([(6, 4), (7, 5)], {}, True),
        ([(6, 4), (7, 6)], {}, True),
        ([(6, 5), (6, 4)], {}, False),
        ([(8, 6), (6, 4)], {}, False),
        ([(6, 4), (4, 6), (7, 5)], {}, True),
        ([(6, 4), (4, 6), (10, 8)], {"final_set": "super_tiebreak"}, True),
        ([(6, 4), (4, 6), (12, 10)], {"final_set": "super_tiebreak"}, True),
        ([(6, 4), (4, 6), (10, 9)], {"final_set": "super_tiebreak"}, False),
        ([(4, 2), (5, 4)], {"games_per_set": 4}, True),
        ([(6, 0)], {"sets_to_win": 1}, True),
    ],
)
def test_racket_sets(score: list[tuple[int, int]], settings: dict[str, object], ok: bool) -> None:
    for sport in (Sport.TENNIS, Sport.PADEL):
        if ok:
            evaluate(sport, settings=settings, sets=sets(*score))
        else:
            with pytest.raises(ValidationFailed):
                evaluate(sport, settings=settings, sets=sets(*score))


def test_wrong_parts_for_sport_are_rejected() -> None:
    with pytest.raises(ValidationFailed):
        evaluate(Sport.TENNIS, home_score=2, away_score=0)
    with pytest.raises(ValidationFailed):
        evaluate(Sport.FOOTBALL, home_score=1, away_score=0, sets=sets((6, 0)))


def test_settings_are_validated() -> None:
    rules = get_rules(Sport.VOLLEYBALL)
    with pytest.raises(ValidationFailed):
        rules.parse_settings({"best_of": 4})
    with pytest.raises(ValidationFailed):
        rules.parse_settings({"unknown": 1})
