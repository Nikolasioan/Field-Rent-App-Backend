"""Fixtures and results: schedule generation, the knockout draw, match editing and result entry."""

import secrets
import uuid
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.time import utcnow
from app.modules.fields.models import Field
from app.modules.leagues.access import (
    LeagueContext,
    get_organized_league,
    get_organized_match,
    get_visible_league,
    is_organizer,
    load_context,
)
from app.modules.leagues.models import (
    League,
    LeagueFormat,
    Match,
    MatchEvent,
    MatchStage,
    MatchStatus,
    Player,
    PlayerMatchStat,
    Team,
)
from app.modules.leagues.presenters import field_names, match_out
from app.modules.leagues.rules import get_rules
from app.modules.leagues.rules.base import MatchContext, Outcome
from app.modules.leagues.rules.football import FootballSettings
from app.modules.leagues.scheduling import (
    BracketSlot,
    assign_groups,
    knockout,
    knockout_seeding,
    round_robin,
    standard_lineup,
)
from app.modules.leagues.schemas import (
    EventOut,
    LineupPlayer,
    MatchCreate,
    MatchDetailOut,
    MatchOut,
    MatchUpdate,
    PlayerStatOut,
    ResultIn,
    ScheduleIn,
    Side,
    WalkoverIn,
)
from app.modules.leagues.standings import build_table
from app.modules.leagues.statistics import suspensions
from app.modules.notifications import events as push_events
from app.modules.users.models import User

MAX_CUSTOM_MATCHES = 500
DEFAULT_KICKOFF = time(20, 0)
_STAGE_ORDER = {MatchStage.LEAGUE: 0, MatchStage.GROUP: 0, MatchStage.KNOCKOUT: 1}


# ---------------------------------------------------------------- listing


def _match_order(match: Match) -> tuple[int, int, datetime, int, str]:
    return (
        _STAGE_ORDER[match.stage],
        match.round,
        match.scheduled_at or datetime.max.replace(tzinfo=ZoneInfo("UTC")),
        match.bracket_index or 0,
        match.group_label or "",
    )


async def list_matches(
    session: AsyncSession, league_id: uuid.UUID, user: User | None, team_id: uuid.UUID | None = None
) -> list[MatchOut]:
    await get_visible_league(session, league_id, user)
    teams = {t.id: t for t in (await session.scalars(select(Team).where(Team.league_id == league_id))).all()}
    stmt = select(Match).where(Match.league_id == league_id)
    if team_id is not None:
        stmt = stmt.where((Match.home_team_id == team_id) | (Match.away_team_id == team_id))
    matches = sorted((await session.scalars(stmt)).all(), key=_match_order)
    fields = await field_names(session, matches)
    return [match_out(m, teams, fields) for m in matches]


async def match_detail(session: AsyncSession, match_id: uuid.UUID, user: User | None) -> MatchDetailOut:
    match = await session.get(Match, match_id)
    if match is None:
        raise NotFound("Match not found")
    try:
        league = await get_visible_league(session, match.league_id, user)
    except NotFound:
        raise NotFound("Match not found") from None
    ctx = await load_context(session, league)
    match = next(m for m in ctx.matches if m.id == match_id)
    teams, players = ctx.team_map, ctx.player_map
    banned = (
        suspensions(ctx.settings, ctx.teams, ctx.matches)
        if ctx.rules.has_suspensions and isinstance(ctx.settings, FootballSettings)
        else {}
    )
    # A ban applies to upcoming matches only; a played match shows who was booked instead.
    show_bans = match.status is not MatchStatus.COMPLETED

    def lineup(team_id: uuid.UUID | None) -> list[LineupPlayer]:
        if team_id is None or team_id not in teams:
            return []
        return [
            LineupPlayer(
                id=p.id,
                name=p.name,
                number=p.number,
                position=p.position,
                suspended=show_bans and banned.get(p.id, 0) > 0,
            )
            for p in sorted(teams[team_id].players, key=lambda p: (p.number is None, p.number or 0, p.name))
        ]

    def name(player_id: uuid.UUID | None) -> str | None:
        return players[player_id].name if player_id in players else None

    fields = await field_names(session, [match])
    base = match_out(match, teams, fields)
    organizer = await is_organizer(session, league.id, user)
    return MatchDetailOut(
        **base.model_dump(),
        league_name=league.name,
        sport=league.sport,
        timezone=league.timezone,
        is_organizer=organizer,
        events=[
            EventOut(
                id=e.id,
                type=e.type,
                team_id=e.team_id,
                player_id=e.player_id,
                player_name=name(e.player_id),
                assist_player_id=e.assist_player_id,
                assist_player_name=name(e.assist_player_id),
                minute=e.minute,
            )
            for e in match.events
        ],
        player_stats=[
            PlayerStatOut(
                player_id=s.player_id,
                player_name=players[s.player_id].name,
                number=players[s.player_id].number,
                team_id=s.team_id,
                stats=s.stats,
            )
            for s in match.player_stats
            if s.player_id in players
        ],
        home_players=lineup(match.home_team_id),
        away_players=lineup(match.away_team_id),
        can_edit_result=organizer and _result_editable(match, ctx),
    )


def _result_editable(match: Match, ctx: LeagueContext) -> bool:
    if match.home_team_id is None or match.away_team_id is None or match.status is MatchStatus.CANCELLED:
        return False
    following = next((m for m in ctx.matches if m.id == match.next_match_id), None)
    return following is None or following.status is not MatchStatus.COMPLETED


# ---------------------------------------------------------------- schedule generation


def _kickoff(league: League, data: ScheduleIn, round_no: int) -> datetime | None:
    if data.start_date is None:
        return None
    day: date = data.start_date + timedelta(days=(round_no - 1) * data.days_between_rounds)
    return datetime.combine(day, data.kickoff_time or DEFAULT_KICKOFF, tzinfo=ZoneInfo(league.timezone))


def _bracket_matches(league: League, slots: list[BracketSlot], data: ScheduleIn) -> list[Match]:
    # Later rounds first: earlier matches reference them through next_match_id.
    return [
        Match(
            id=slot.id,
            league_id=league.id,
            stage=MatchStage.KNOCKOUT,
            round=slot.round,
            bracket_index=slot.index,
            home_team_id=slot.home,
            away_team_id=slot.away,
            next_match_id=slot.next_id,
            next_slot=slot.next_slot,
            scheduled_at=_kickoff(league, data, slot.round),
            status=MatchStatus.SCHEDULED,
            detail={},
        )
        for slot in sorted(slots, key=lambda s: -s.round)
    ]


async def _has_results(session: AsyncSession, league_id: uuid.UUID) -> bool:
    found = await session.scalar(
        select(Match.id).where(Match.league_id == league_id, Match.status == MatchStatus.COMPLETED).limit(1)
    )
    return found is not None


async def generate_schedule(
    session: AsyncSession, league_id: uuid.UUID, user: User, data: ScheduleIn
) -> list[MatchOut]:
    league = await get_organized_league(session, league_id, user)
    if league.format is LeagueFormat.CUSTOM:
        raise Conflict("Custom leagues have no generated schedule; add matches one by one", code="custom_format")
    if await _has_results(session, league.id):
        raise Conflict("The schedule cannot be regenerated after results are entered", code="results_exist")
    ctx = await load_context(session, league)
    teams = list(ctx.teams)
    if len(teams) < 2:
        raise Conflict("Add at least two teams first", code="not_enough_teams")
    if data.shuffle:
        secrets.SystemRandom().shuffle(teams)
    ids = [t.id for t in teams]
    await session.execute(delete(Match).where(Match.league_id == league.id))
    for team in teams:
        team.group_label = None

    matches: list[Match] = []
    settings = ctx.settings
    if league.format is LeagueFormat.ROUND_ROBIN:
        matches = [
            Match(
                league_id=league.id,
                stage=MatchStage.LEAGUE,
                round=f.round,
                home_team_id=f.home,
                away_team_id=f.away,
                scheduled_at=_kickoff(league, data, f.round),
                status=MatchStatus.SCHEDULED,
                detail={},
            )
            for f in round_robin(ids, settings.legs)
        ]
    elif league.format is LeagueFormat.KNOCKOUT:
        matches = _bracket_matches(league, knockout(standard_lineup(ids)), data)
    else:
        groups, advance = settings.groups, settings.advance_per_group
        if len(teams) < groups * (advance + 1):
            raise Conflict(
                f"{groups} groups with {advance} qualifying each need at least {groups * (advance + 1)} teams",
                code="not_enough_teams",
            )
        labels = assign_groups(ids, groups)
        for team in teams:
            team.group_label = labels[team.id]
        for label in sorted(set(labels.values())):
            members = [t for t in ids if labels[t] == label]
            matches += [
                Match(
                    league_id=league.id,
                    stage=MatchStage.GROUP,
                    group_label=label,
                    round=f.round,
                    home_team_id=f.home,
                    away_team_id=f.away,
                    scheduled_at=_kickoff(league, data, f.round),
                    status=MatchStatus.SCHEDULED,
                    detail={},
                )
                for f in round_robin(members, settings.legs)
            ]
    session.add_all(matches)
    await session.flush()
    await push_events.fixtures_published(session, league, user)
    return await list_matches(session, league.id, user)


async def start_knockout(session: AsyncSession, league_id: uuid.UUID, user: User, data: ScheduleIn) -> list[MatchOut]:
    """Draw the bracket from the group tables: winners first, keeping teams of one group apart."""
    league = await get_organized_league(session, league_id, user)
    if league.format is not LeagueFormat.GROUPS_KNOCKOUT:
        raise Conflict("Only group leagues have a knockout stage to start", code="wrong_format")
    ctx = await load_context(session, league)
    if any(m.stage is MatchStage.KNOCKOUT for m in ctx.matches):
        raise Conflict("The knockout stage has already started", code="knockout_started")
    group_matches = [m for m in ctx.matches if m.stage is MatchStage.GROUP]
    if not group_matches or any(m.status not in (MatchStatus.COMPLETED, MatchStatus.CANCELLED) for m in group_matches):
        raise Conflict("Finish every group match first", code="groups_unfinished")

    tables = {
        label: build_table(ctx.rules, ctx.settings, [t for t in ctx.teams if t.group_label == label], ctx.matches)
        for label in sorted({t.group_label for t in ctx.teams if t.group_label})
    }
    qualifiers: list[tuple[uuid.UUID, str]] = []
    for place in range(ctx.settings.advance_per_group):
        tier = [(rows[place], label) for label, rows in tables.items() if len(rows) > place]
        # Teams finishing in the same place are ranked against each other with the sport's tie-breakers.
        tier.sort(key=lambda item: ctx.rules.sort_key(item[0]))
        qualifiers += [(row.team_id, label) for row, label in tier]
    if len(qualifiers) < 2:
        raise Conflict("Not enough teams qualify for a knockout stage", code="not_enough_teams")

    matches = _bracket_matches(league, knockout(knockout_seeding(qualifiers)), data)
    session.add_all(matches)
    await session.flush()
    await push_events.fixtures_published(session, league, user)
    return await list_matches(session, league.id, user)


# ---------------------------------------------------------------- manual matches


async def _resolve_field(session: AsyncSession, league: League, field_id: uuid.UUID | None) -> uuid.UUID | None:
    if field_id is None:
        return None
    found = None
    if league.company_id is not None:
        found = await session.scalar(
            select(Field.id).where(Field.id == field_id, Field.company_id == league.company_id)
        )
    if found is None:
        raise ValidationFailed(
            "Choose a field of the venue hosting the league",
            details=[{"field": "field_id", "message": "Not a field of the league's venue"}],
        )
    return found


def _aware(value: datetime | None, league: League) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=ZoneInfo(league.timezone))
    return value


async def create_match(session: AsyncSession, league_id: uuid.UUID, user: User, data: MatchCreate) -> MatchOut:
    league = await get_organized_league(session, league_id, user)
    if league.format is not LeagueFormat.CUSTOM:
        raise Conflict("Matches are generated by the schedule in this format", code="wrong_format")
    if data.home_team_id == data.away_team_id:
        raise ValidationFailed("A team cannot play itself", details=[{"field": "away_team_id", "message": "Same team"}])
    found = set(
        (
            await session.scalars(
                select(Team.id).where(Team.league_id == league.id, Team.id.in_([data.home_team_id, data.away_team_id]))
            )
        ).all()
    )
    if len(found) != 2:
        raise NotFound("Team not found")
    count = await session.scalar(select(func.count()).where(Match.league_id == league.id)) or 0
    if count >= MAX_CUSTOM_MATCHES:
        raise Conflict(f"A league can have up to {MAX_CUSTOM_MATCHES} matches", code="match_limit")
    match = Match(
        league_id=league.id,
        stage=MatchStage.KNOCKOUT if data.knockout else MatchStage.LEAGUE,
        round=data.round,
        home_team_id=data.home_team_id,
        away_team_id=data.away_team_id,
        scheduled_at=_aware(data.scheduled_at, league),
        field_id=await _resolve_field(session, league, data.field_id),
        location=data.location,
        status=MatchStatus.SCHEDULED,
        detail={},
    )
    session.add(match)
    await session.flush()
    await push_events.fixtures_published(session, league, user)
    teams = {t.id: t for t in (await session.scalars(select(Team).where(Team.id.in_(found)))).all()}
    return match_out(match, teams, await field_names(session, [match]))


async def update_match(session: AsyncSession, match_id: uuid.UUID, user: User, data: MatchUpdate) -> MatchOut:
    league, match = await get_organized_match(session, match_id, user)
    before = (match.scheduled_at, match.field_id, match.location, match.status)
    changes = data.model_dump(exclude_unset=True)
    if "field_id" in changes:
        match.field_id = await _resolve_field(session, league, changes.pop("field_id"))
    if "scheduled_at" in changes:
        match.scheduled_at = _aware(changes.pop("scheduled_at"), league)
    if "location" in changes:
        match.location = changes.pop("location")
    status = changes.get("status")
    if status is not None and status != match.status:
        if match.status is MatchStatus.COMPLETED:
            raise Conflict("Remove the result before changing the match status", code="match_completed")
        if status is MatchStatus.CANCELLED and match.stage is MatchStage.KNOCKOUT:
            raise Conflict("A knockout match needs a winner; record a walkover instead", code="knockout_needs_winner")
        match.status = status
    await session.flush()
    teams = await _teams_of(session, match)
    if (match.scheduled_at, match.field_id, match.location, match.status) != before:
        await push_events.match_changed(session, league, match, teams, user)
    return match_out(match, teams, await field_names(session, [match]))


async def delete_match(session: AsyncSession, match_id: uuid.UUID, user: User) -> None:
    league, match = await get_organized_match(session, match_id, user)
    if league.format is not LeagueFormat.CUSTOM:
        raise Conflict("Generated fixtures cannot be deleted one by one; cancel the match instead", code="wrong_format")
    if match.status is MatchStatus.COMPLETED:
        raise Conflict("Remove the result first", code="match_completed")
    await session.delete(match)
    await session.flush()


async def _teams_of(session: AsyncSession, match: Match) -> dict[uuid.UUID, Team]:
    ids = [i for i in (match.home_team_id, match.away_team_id) if i is not None]
    return {t.id: t for t in (await session.scalars(select(Team).where(Team.id.in_(ids)))).all()}


# ---------------------------------------------------------------- results


async def _next_match(session: AsyncSession, match: Match) -> Match | None:
    if match.next_match_id is None:
        return None
    return await session.scalar(select(Match).where(Match.id == match.next_match_id).with_for_update())


async def _check_result_allowed(session: AsyncSession, match: Match) -> Match | None:
    if match.home_team_id is None or match.away_team_id is None:
        raise Conflict("Both teams must be known before a result is entered", code="teams_unknown")
    if match.status is MatchStatus.CANCELLED:
        raise Conflict("This match was cancelled", code="match_cancelled")
    following = await _next_match(session, match)
    if following is not None and following.status is MatchStatus.COMPLETED:
        raise Conflict("The next bracket match is already played; remove its result first", code="bracket_locked")
    return following


async def _apply(session: AsyncSession, match: Match, outcome: Outcome, following: Match | None) -> MatchOut:
    await session.refresh(match, ["events", "player_stats"])
    match.events = [
        MatchEvent(
            type=e.type, team_id=e.team_id, player_id=e.player_id, assist_player_id=e.assist_player_id, minute=e.minute
        )
        for e in outcome.events
    ]
    match.player_stats = [
        PlayerMatchStat(player_id=s.player_id, team_id=s.team_id, stats=s.stats) for s in outcome.stats
    ]
    match.home_score, match.away_score = outcome.home_score, outcome.away_score
    match.detail = outcome.detail
    match.status = MatchStatus.COMPLETED
    match.completed_at = utcnow()
    if outcome.winner is None:
        match.winner_team_id = None
    else:
        match.winner_team_id = match.home_team_id if outcome.winner is Side.HOME else match.away_team_id
    if following is not None and match.next_slot in ("home", "away"):
        setattr(following, f"{match.next_slot}_team_id", match.winner_team_id)
    await session.flush()
    teams = await _teams_of(session, match)
    return match_out(match, teams, await field_names(session, [match]))


async def submit_result(session: AsyncSession, match_id: uuid.UUID, user: User, data: ResultIn) -> MatchOut:
    league, match = await get_organized_match(session, match_id, user)
    following = await _check_result_allowed(session, match)
    assert match.home_team_id is not None and match.away_team_id is not None
    rules = get_rules(league.sport)
    roster = (
        await session.execute(
            select(Player.id, Player.team_id).where(Player.team_id.in_([match.home_team_id, match.away_team_id]))
        )
    ).all()
    ctx = MatchContext(
        home_team_id=match.home_team_id,
        away_team_id=match.away_team_id,
        home_players=frozenset(r.id for r in roster if r.team_id == match.home_team_id),
        away_players=frozenset(r.id for r in roster if r.team_id == match.away_team_id),
        knockout=match.stage is MatchStage.KNOCKOUT,
    )
    outcome = rules.evaluate(rules.parse_settings(league.settings), data, ctx)
    result = await _apply(session, match, outcome, following)
    await push_events.match_result(session, league, match, await _teams_of(session, match), user)
    return result


async def record_walkover(session: AsyncSession, match_id: uuid.UUID, user: User, data: WalkoverIn) -> MatchOut:
    league, match = await get_organized_match(session, match_id, user)
    following = await _check_result_allowed(session, match)
    rules = get_rules(league.sport)
    outcome = rules.walkover(rules.parse_settings(league.settings), data.winner)
    result = await _apply(session, match, outcome, following)
    await push_events.match_result(session, league, match, await _teams_of(session, match), user)
    return result


async def clear_result(session: AsyncSession, match_id: uuid.UUID, user: User) -> MatchOut:
    league, match = await get_organized_match(session, match_id, user)
    if match.status is not MatchStatus.COMPLETED:
        raise Conflict("This match has no result", code="no_result")
    following = await _check_result_allowed(session, match)
    await session.refresh(match, ["events", "player_stats"])
    match.events = []
    match.player_stats = []
    match.home_score = match.away_score = None
    match.winner_team_id = None
    match.detail = {}
    match.status = MatchStatus.SCHEDULED
    match.completed_at = None
    if following is not None and match.next_slot in ("home", "away"):
        setattr(following, f"{match.next_slot}_team_id", None)
    await session.flush()
    await push_events.result_cleared(session, league, match)
    teams = await _teams_of(session, match)
    return match_out(match, teams, await field_names(session, [match]))
