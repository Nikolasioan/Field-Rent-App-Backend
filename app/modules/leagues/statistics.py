"""Player statistics: season totals, leaderboards and football suspensions."""

import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from app.modules.leagues.models import EventType, Match, Team
from app.modules.leagues.rules.base import LeaderCategory, SportRules
from app.modules.leagues.rules.football import SCORING, FootballSettings
from app.modules.leagues.standings import chronological, is_played

LEADERS_PER_CATEGORY = 10


@dataclass
class PlayerTotals:
    appearances: int = 0  # matches with a box-score line or an event
    # Box-score sums plus football's goals, assists, yellow_cards and red_cards
    # (red_cards counts straight reds and second-yellow dismissals).
    stats: Counter[str] = field(default_factory=Counter)


@dataclass
class Leader:
    player_id: uuid.UUID
    team_id: uuid.UUID
    value: int
    games: int


def player_totals(rules: SportRules, matches: Iterable[Match]) -> dict[uuid.UUID, PlayerTotals]:
    totals: defaultdict[uuid.UUID, PlayerTotals] = defaultdict(PlayerTotals)
    for match in matches:
        if not is_played(match):
            continue
        involved: set[uuid.UUID] = set()
        yellows: Counter[uuid.UUID] = Counter()
        for event in match.events:
            if event.player_id is not None:
                involved.add(event.player_id)
                player = totals[event.player_id]
                if event.type in SCORING:
                    player.stats["goals"] += 1
                elif event.type is EventType.YELLOW_CARD:
                    player.stats["yellow_cards"] += 1
                    yellows[event.player_id] += 1
                elif event.type is EventType.RED_CARD:
                    player.stats["red_cards"] += 1
            if event.assist_player_id is not None:
                involved.add(event.assist_player_id)
                totals[event.assist_player_id].stats["assists"] += 1
        for player_id, count in yellows.items():
            if count >= 2:
                totals[player_id].stats["red_cards"] += 1
        for line in match.player_stats:
            involved.add(line.player_id)
            totals[line.player_id].stats.update(line.stats)
        for player_id in involved:
            totals[player_id].appearances += 1
    return dict(totals)


def leaders(
    category: LeaderCategory, totals: dict[uuid.UUID, PlayerTotals], team_of: dict[uuid.UUID, uuid.UUID]
) -> list[Leader]:
    entries = []
    for player_id, total in totals.items():
        if player_id not in team_of:
            continue
        value = total.stats.get(category.key, 0)
        if value > 0:
            entries.append(Leader(player_id, team_of[player_id], value, total.appearances))
    entries.sort(key=lambda e: (-e.value, e.games))
    return entries[:LEADERS_PER_CATEGORY]


def suspensions(settings: FootballSettings, teams: Sequence[Team], matches: Sequence[Match]) -> dict[uuid.UUID, int]:
    """Matches each player still has to sit out.

    Walks every team's played matches in order: a ban is served by each later match of the team,
    a red card (or two yellows in one match) adds `red_card_suspension_matches`, and every
    `yellow_cards_for_suspension` single yellows add one more match.
    """
    pending: dict[uuid.UUID, int] = {}
    ordered = [m for m in chronological(matches) if is_played(m)]
    for team in teams:
        players = {p.id for p in team.players}
        accumulated: Counter[uuid.UUID] = Counter()
        for match in ordered:
            if team.id not in (match.home_team_id, match.away_team_id):
                continue
            for player_id in list(pending):
                if player_id in players and pending[player_id] > 0:
                    pending[player_id] -= 1
            yellows: Counter[uuid.UUID] = Counter()
            reds: set[uuid.UUID] = set()
            for event in match.events:
                if event.player_id not in players or event.player_id is None:
                    continue
                if event.type is EventType.YELLOW_CARD:
                    yellows[event.player_id] += 1
                elif event.type is EventType.RED_CARD:
                    reds.add(event.player_id)
            for player_id in set(yellows) | reds:
                if player_id in reds or yellows[player_id] >= 2:
                    pending[player_id] = pending.get(player_id, 0) + settings.red_card_suspension_matches
                if yellows[player_id] == 1 and settings.yellow_cards_for_suspension:
                    accumulated[player_id] += 1
                    if accumulated[player_id] % settings.yellow_cards_for_suspension == 0:
                        pending[player_id] = pending.get(player_id, 0) + 1
    return {player_id: count for player_id, count in pending.items() if count > 0}
