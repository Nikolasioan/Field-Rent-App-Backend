"""Leagues, teams and players: creation, editing and the read views (table, statistics, team page)."""

import uuid
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import Select, delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.schemas import Page, PageParams
from app.modules.companies.models import Company
from app.modules.fields.models import Sport
from app.modules.leagues.access import (
    LeagueContext,
    get_organized_league,
    get_organized_team,
    get_roster_player,
    get_roster_team,
    get_visible_league,
    is_organizer,
    load_context,
    manages,
    role_of,
)
from app.modules.leagues.follows import follows_league, follows_team
from app.modules.leagues.models import (
    JoinRequest,
    JoinRequestStatus,
    League,
    LeagueFollow,
    LeagueFormat,
    LeagueMember,
    LeagueRole,
    Match,
    MatchEvent,
    MatchStage,
    MatchStatus,
    Player,
    PlayerMatchStat,
    Team,
    TeamFollow,
)
from app.modules.leagues.presenters import field_names, league_status, match_out, team_brief, team_out
from app.modules.leagues.rules import get_rules
from app.modules.leagues.rules.base import FORMAT_KEYS
from app.modules.leagues.rules.football import FootballSettings
from app.modules.leagues.schemas import (
    CompanyBrief,
    JoinRequestBrief,
    LeaderCategoryOut,
    LeaderEntry,
    LeagueCreate,
    LeagueOut,
    LeagueStatsOut,
    LeagueSummaryOut,
    LeagueUpdate,
    PlayerCreate,
    PlayerOut,
    PlayerUpdate,
    StandingGroup,
    StandingRow,
    StandingsOut,
    SuspensionOut,
    TeamCreate,
    TeamDetailOut,
    TeamOut,
    TeamUpdate,
)
from app.modules.leagues.share import share_url
from app.modules.leagues.standings import build_table, team_form
from app.modules.leagues.statistics import leaders, player_totals, suspensions
from app.modules.users.models import User, UserRole

MAX_LEAGUES_PER_ORGANIZER = 30
MAX_TEAMS = 32  # app-wide ceiling; organizers may set a lower cap (League.max_teams)
MAX_PLAYERS_PER_TEAM = 40


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ---------------------------------------------------------------- leagues


def _counts() -> dict[str, Any]:
    done = (MatchStatus.COMPLETED, MatchStatus.CANCELLED)
    return {
        "teams": select(func.count()).where(Team.league_id == League.id).scalar_subquery(),
        "matches": select(func.count()).where(Match.league_id == League.id).scalar_subquery(),
        "done": select(func.count()).where(Match.league_id == League.id, Match.status.in_(done)).scalar_subquery(),
        "knockout": select(func.count())
        .where(Match.league_id == League.id, Match.stage == MatchStage.KNOCKOUT)
        .scalar_subquery(),
    }


def _summary_query() -> Select[Any]:
    counts = _counts()
    return select(
        League,
        Company,
        counts["teams"].label("teams"),
        counts["matches"].label("matches"),
        counts["done"].label("done"),
        counts["knockout"].label("knockout"),
    ).outerjoin(Company, Company.id == League.company_id)


def _company_brief(company: Company | None) -> CompanyBrief | None:
    return CompanyBrief(id=company.id, name=company.name, city=company.city) if company else None


def _summary(row: Any, role: LeagueRole | None) -> LeagueSummaryOut:
    league: League = row.League
    return LeagueSummaryOut(
        id=league.id,
        name=league.name,
        season=league.season,
        sport=league.sport,
        format=league.format,
        status=league_status(league.format, row.matches, row.done, row.knockout),
        is_public=league.is_public,
        is_organizer=role is not None and role.runs_league,
        is_member=role is not None,
        my_role=role,
        team_count=row.teams,
        max_teams=league.max_teams,
        company=_company_brief(row.Company),
        created_at=league.created_at,
    )


async def list_leagues(
    session: AsyncSession,
    user: User | None,
    page: PageParams,
    *,
    sport: Sport | None = None,
    query: str | None = None,
    mine: bool = False,
    following: bool = False,
    company_id: uuid.UUID | None = None,
) -> Page[LeagueSummaryOut]:
    conditions: list[Any] = []
    if (mine or following) and user is None:
        return Page(items=[], total=0, page=page.page, page_size=page.page_size)
    if mine:
        assert user is not None
        # Leagues they organize and leagues they joined (invited, or their team was accepted).
        conditions.append(League.id.in_(_member_leagues(user)))
    elif following:
        assert user is not None
        # Leagues they follow, or where they follow a team; private ones only while they still belong.
        conditions.append(_followed_leagues(user))
        conditions.append(or_(League.is_public.is_(True), League.id.in_(_member_leagues(user))))
    else:
        conditions.append(League.is_public.is_(True))
    if sport is not None:
        conditions.append(League.sport == sport)
    if company_id is not None:
        conditions.append(League.company_id == company_id)
    if query:
        pattern = f"%{_escape_like(query.strip()[:100])}%"
        conditions.append(or_(League.name.ilike(pattern, escape="\\"), League.season.ilike(pattern, escape="\\")))

    total = await session.scalar(select(func.count()).select_from(League).where(*conditions)) or 0
    rows = (
        await session.execute(
            _summary_query()
            .where(*conditions)
            .order_by(League.created_at.desc(), League.id)
            .offset(page.offset)
            .limit(page.page_size)
        )
    ).all()
    roles: dict[uuid.UUID, LeagueRole] = {}
    if user is not None and rows:
        ids = [r.League.id for r in rows]
        roles = dict(
            (
                await session.execute(
                    select(LeagueMember.league_id, LeagueMember.role).where(
                        LeagueMember.user_id == user.id, LeagueMember.league_id.in_(ids)
                    )
                )
            ).all()
        )
        if user.role is UserRole.ADMIN:
            roles = dict.fromkeys(ids, LeagueRole.MAIN)
    items = [_summary(r, roles.get(r.League.id)) for r in rows]
    return Page(items=items, total=total, page=page.page, page_size=page.page_size)


def _member_leagues(user: User) -> Select[Any]:
    return select(LeagueMember.league_id).where(LeagueMember.user_id == user.id)


def _followed_leagues(user: User) -> Any:
    """Leagues someone follows, directly or through one of their teams."""
    by_team = select(Team.league_id).join(TeamFollow, TeamFollow.team_id == Team.id)
    return or_(
        League.id.in_(select(LeagueFollow.league_id).where(LeagueFollow.user_id == user.id)),
        League.id.in_(by_team.where(TeamFollow.user_id == user.id)),
    )


async def _check_company(session: AsyncSession, company_id: uuid.UUID, user: User) -> Company:
    company = await session.scalar(
        select(Company).where(Company.id == company_id, Company.owner_id == user.id, Company.is_active.is_(True))
    )
    if company is None:
        raise NotFound("Company not found")
    return company


def _check_timezone(name: str) -> None:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationFailed("Unknown time zone", details=[{"field": "timezone", "message": "Unknown"}]) from exc


async def create_league(session: AsyncSession, user: User, data: LeagueCreate) -> LeagueOut:
    owned = await session.scalar(select(func.count()).where(League.organizer_id == user.id)) or 0
    if owned >= MAX_LEAGUES_PER_ORGANIZER:
        raise Conflict(f"You can organize up to {MAX_LEAGUES_PER_ORGANIZER} leagues", code="league_limit")
    _check_timezone(data.timezone)
    if data.company_id is not None:
        await _check_company(session, data.company_id, user)
    rules = get_rules(data.sport)
    settings = rules.parse_settings(data.settings)
    league = League(
        organizer_id=user.id,
        company_id=data.company_id,
        name=data.name,
        season=data.season,
        description=data.description,
        sport=data.sport,
        format=data.format,
        is_public=data.is_public,
        max_teams=data.max_teams,
        timezone=data.timezone,
        settings=settings.model_dump(),
    )
    session.add(league)
    await session.flush()
    session.add(LeagueMember(league_id=league.id, user_id=user.id, role=LeagueRole.MAIN))
    await session.flush()
    return await league_detail(session, league.id, user)


async def main_coordinator_names(session: AsyncSession, league_id: uuid.UUID) -> str:
    """ "Organized by": the main coordinators, longest-serving first."""
    names = (
        await session.scalars(
            select(User.full_name)
            .join(LeagueMember, LeagueMember.user_id == User.id)
            .where(LeagueMember.league_id == league_id, LeagueMember.role == LeagueRole.MAIN)
            .order_by(LeagueMember.role_since, LeagueMember.created_at)
        )
    ).all()
    return ", ".join(names)


async def league_detail(session: AsyncSession, league_id: uuid.UUID, user: User | None) -> LeagueOut:
    row = (await session.execute(_summary_query().where(League.id == league_id))).one_or_none()
    if row is None:
        raise NotFound("League not found")
    league: League = row.League
    role = await role_of(session, league.id, user)
    organizer_view = role is not None and role.runs_league
    if not (league.is_public or role is not None):
        raise NotFound("League not found")
    summary = _summary(row, role)
    ctx = await load_context(session, league)
    group_matches = [m for m in ctx.matches if m.stage is MatchStage.GROUP]
    knockout_started = row.knockout > 0
    return LeagueOut(
        **summary.model_dump(),
        description=league.description,
        timezone=league.timezone,
        organizer_name=await main_coordinator_names(session, league.id),
        settings=ctx.settings.model_dump(),
        teams=[team_out(t, organizer=organizer_view, viewer=user) for t in ctx.teams],
        has_schedule=row.matches > 0,
        has_results=any(m.status is MatchStatus.COMPLETED for m in ctx.matches),
        match_count=row.matches,
        completed_count=row.done,
        can_start_knockout=(
            league.format is LeagueFormat.GROUPS_KNOCKOUT
            and not knockout_started
            and bool(group_matches)
            and all(m.status in (MatchStatus.COMPLETED, MatchStatus.CANCELLED) for m in group_matches)
        ),
        knockout_started=knockout_started,
        is_following=await follows_league(session, league.id, user),
        share_url=share_url(league.id) if league.is_public else None,
        **(await _membership_view(session, league, user, organizer_view, row.teams, row.matches > 0)),
    )


async def _membership_view(
    session: AsyncSession, league: League, user: User | None, organizer_view: bool, teams: int, has_matches: bool
) -> dict[str, Any]:
    """Who may join and how, as this person sees it."""
    closed = join_closed_reason(league, teams, has_matches)
    view: dict[str, Any] = {"accepts_requests": league.is_public and league.accepts_requests, "join_closed": closed}
    if organizer_view:
        view["pending_requests"] = (
            await session.scalar(
                select(func.count()).where(
                    JoinRequest.league_id == league.id, JoinRequest.status == JoinRequestStatus.PENDING
                )
            )
            or 0
        )
        view["member_count"] = (
            await session.scalar(select(func.count()).where(LeagueMember.league_id == league.id)) or 0
        )
        view["invite_code"] = league.invite_code
        return view
    if user is None:
        return view
    latest = await session.scalar(
        select(JoinRequest)
        .where(JoinRequest.league_id == league.id, JoinRequest.user_id == user.id)
        .order_by(JoinRequest.created_at.desc())
        .limit(1)
    )
    if latest is not None:
        view["my_request"] = JoinRequestBrief(
            id=latest.id,
            status=latest.status,
            team_name=latest.team_name,
            decline_reason=latest.decline_reason,
            created_at=latest.created_at,
        )
    has_team = await session.scalar(select(exists().where(Team.league_id == league.id, Team.manager_id == user.id)))
    view["can_request"] = bool(
        view["accepts_requests"]
        and closed is None
        and not has_team
        and (latest is None or latest.status is not JoinRequestStatus.PENDING)
    )
    return view


def join_closed_reason(league: League, teams: int, has_matches: bool) -> str | None:
    """Why no team can come in right now: the fixtures are drawn, or every place is taken."""
    if _teams_locked(league, has_matches):
        return "schedule"
    if teams >= team_cap(league):
        return "full"
    return None


def team_cap(league: League) -> int:
    """How many teams the league takes: the organizer's own limit, or the app-wide one."""
    return league.max_teams or MAX_TEAMS


async def update_league(session: AsyncSession, league_id: uuid.UUID, user: User, data: LeagueUpdate) -> LeagueOut:
    league = await get_organized_league(session, league_id, user, main=True)
    changes = data.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] is None:
        raise ValidationFailed("Name cannot be empty", details=[{"field": "name", "message": "Required"}])
    for flag in ("is_public", "accepts_requests"):
        if flag in changes and changes[flag] is None:
            changes.pop(flag)
    if changes.get("is_public") is False and league.is_public:
        await _drop_outside_followers(session, league)
    if changes.get("company_id") is not None:
        await _check_company(session, changes["company_id"], user)
    if changes.get("max_teams") is not None:
        teams = await session.scalar(select(func.count()).where(Team.league_id == league.id)) or 0
        if changes["max_teams"] < teams:
            raise ValidationFailed(
                f"The league already has {teams} teams; the limit can't be lower",
                code="below_team_count",
                details=[{"field": "max_teams", "message": f"At least {teams}"}],
            )
    if "settings" in changes:
        raw = changes.pop("settings") or {}
        league.settings = await _merged_settings(session, league, raw)
    for key, value in changes.items():
        setattr(league, key, value)
    await session.flush()
    return await league_detail(session, league.id, user)


async def _drop_outside_followers(session: AsyncSession, league: League) -> None:
    """A league turning private stops sending its news to people who are no longer allowed to see it."""
    allowed = select(LeagueMember.user_id).where(LeagueMember.league_id == league.id)
    await session.execute(
        delete(LeagueFollow).where(
            LeagueFollow.league_id == league.id,
            LeagueFollow.user_id.not_in(allowed),
        )
    )
    await session.execute(
        delete(TeamFollow).where(
            TeamFollow.team_id.in_(select(Team.id).where(Team.league_id == league.id)),
            TeamFollow.user_id.not_in(allowed),
        )
    )


async def _merged_settings(session: AsyncSession, league: League, raw: dict[str, Any]) -> dict[str, Any]:
    rules = get_rules(league.sport)
    current = rules.parse_settings(league.settings).model_dump()
    merged = rules.parse_settings({**current, **raw}).model_dump()
    changed = {key for key in merged if merged[key] != current.get(key)}
    if changed & FORMAT_KEYS and await _has_matches(session, league.id):
        raise Conflict("The fixture format cannot change after the schedule is created", code="settings_locked")
    if changed & rules.scoring_keys and await _has_results(session, league.id):
        raise Conflict("Scoring rules cannot change after results are entered", code="settings_locked")
    return merged


async def _has_matches(session: AsyncSession, league_id: uuid.UUID) -> bool:
    return await session.scalar(select(Match.id).where(Match.league_id == league_id).limit(1)) is not None


async def _has_results(session: AsyncSession, league_id: uuid.UUID) -> bool:
    found = await session.scalar(
        select(Match.id).where(Match.league_id == league_id, Match.status == MatchStatus.COMPLETED).limit(1)
    )
    return found is not None


async def delete_league(session: AsyncSession, league_id: uuid.UUID, user: User) -> None:
    league = await get_organized_league(session, league_id, user, main=True)
    await session.delete(league)
    await session.flush()


# ---------------------------------------------------------------- teams


def _teams_locked(league: League, has_matches: bool) -> bool:
    """Fixtures are generated from the team list, so it is frozen once they exist (custom leagues excepted)."""
    return has_matches and league.format is not LeagueFormat.CUSTOM


async def _check_team_name(
    session: AsyncSession, league_id: uuid.UUID, name: str, exclude: uuid.UUID | None = None
) -> None:
    stmt = select(Team.id).where(Team.league_id == league_id, func.lower(Team.name) == name.lower())
    if exclude is not None:
        stmt = stmt.where(Team.id != exclude)
    if await session.scalar(stmt) is not None:
        raise Conflict("A team with this name is already in the league", code="team_exists")


async def add_team(session: AsyncSession, league_id: uuid.UUID, user: User, data: TeamCreate) -> TeamOut:
    league = await get_organized_league(session, league_id, user)
    if _teams_locked(league, await _has_matches(session, league.id)):
        raise Conflict("Teams cannot be added after the schedule is created", code="schedule_exists")
    count = await session.scalar(select(func.count()).where(Team.league_id == league.id)) or 0
    if count >= team_cap(league):
        raise Conflict(f"The league is full ({team_cap(league)} teams)", code="team_limit")
    await _check_team_name(session, league.id, data.name)
    seed = data.seed
    if seed is None:
        seed = (await session.scalar(select(func.max(Team.seed)).where(Team.league_id == league.id)) or 0) + 1
    team = Team(league_id=league.id, **data.model_dump(exclude={"seed"}), seed=seed)
    session.add(team)
    await session.flush()
    return team_out(team, organizer=True, viewer=user, player_count=0)


async def update_team(session: AsyncSession, team_id: uuid.UUID, user: User, data: TeamUpdate) -> TeamOut:
    league, team = await get_organized_team(session, team_id, user)
    changes = data.model_dump(exclude_unset=True)
    if "name" in changes:
        if changes["name"] is None:
            raise ValidationFailed("Name cannot be empty", details=[{"field": "name", "message": "Required"}])
        await _check_team_name(session, league.id, changes["name"], exclude=team.id)
    if "seed" in changes:
        if changes["seed"] is None:
            changes.pop("seed")
        elif changes["seed"] != team.seed and _teams_locked(league, await _has_matches(session, league.id)):
            raise Conflict("Seeds cannot change after the schedule is created", code="schedule_exists")
    for key, value in changes.items():
        setattr(team, key, value)
    await session.flush()
    count = await session.scalar(select(func.count()).where(Player.team_id == team.id)) or 0
    return team_out(team, organizer=True, viewer=user, player_count=count)


async def delete_team(session: AsyncSession, team_id: uuid.UUID, user: User) -> None:
    league, team = await get_organized_team(session, team_id, user)
    plays = await session.scalar(
        select(Match.id).where(or_(Match.home_team_id == team.id, Match.away_team_id == team.id)).limit(1)
    )
    if _teams_locked(league, await _has_matches(session, league.id)) or plays is not None:
        raise Conflict("This team already has fixtures", code="schedule_exists")
    await session.delete(team)
    await session.flush()


# ---------------------------------------------------------------- players


async def _check_number(
    session: AsyncSession, team_id: uuid.UUID, number: int | None, exclude: uuid.UUID | None = None
) -> None:
    if number is None:
        return
    stmt = select(Player.id).where(Player.team_id == team_id, Player.number == number)
    if exclude is not None:
        stmt = stmt.where(Player.id != exclude)
    if await session.scalar(stmt) is not None:
        raise Conflict("Another player of the team wears this number", code="number_taken")


async def add_player(session: AsyncSession, team_id: uuid.UUID, user: User, data: PlayerCreate) -> PlayerOut:
    _, team = await get_roster_team(session, team_id, user)
    count = await session.scalar(select(func.count()).where(Player.team_id == team.id)) or 0
    if count >= MAX_PLAYERS_PER_TEAM:
        raise Conflict(f"A team can have up to {MAX_PLAYERS_PER_TEAM} players", code="player_limit")
    await _check_number(session, team.id, data.number)
    player = Player(team_id=team.id, **data.model_dump())
    session.add(player)
    await session.flush()
    return PlayerOut(id=player.id, name=player.name, number=player.number, position=player.position)


async def update_player(session: AsyncSession, player_id: uuid.UUID, user: User, data: PlayerUpdate) -> PlayerOut:
    _, player = await get_roster_player(session, player_id, user)
    changes = data.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] is None:
        raise ValidationFailed("Name cannot be empty", details=[{"field": "name", "message": "Required"}])
    if "number" in changes:
        await _check_number(session, player.team_id, changes["number"], exclude=player.id)
    for key, value in changes.items():
        setattr(player, key, value)
    await session.flush()
    return PlayerOut(id=player.id, name=player.name, number=player.number, position=player.position)


async def delete_player(session: AsyncSession, player_id: uuid.UUID, user: User) -> None:
    _, player = await get_roster_player(session, player_id, user)
    in_events = await session.scalar(
        select(MatchEvent.id)
        .where(or_(MatchEvent.player_id == player.id, MatchEvent.assist_player_id == player.id))
        .limit(1)
    )
    in_stats = await session.scalar(select(PlayerMatchStat.id).where(PlayerMatchStat.player_id == player.id).limit(1))
    if in_events is not None or in_stats is not None:
        raise Conflict("This player has match records; edit those results first", code="player_has_records")
    await session.delete(player)
    await session.flush()


# ---------------------------------------------------------------- read views


def _suspensions(ctx: LeagueContext) -> dict[uuid.UUID, int]:
    if not ctx.rules.has_suspensions:
        return {}
    assert isinstance(ctx.settings, FootballSettings)
    return suspensions(ctx.settings, ctx.teams, ctx.matches)


async def standings(session: AsyncSession, league_id: uuid.UUID, user: User | None) -> StandingsOut:
    league = await get_visible_league(session, league_id, user)
    ctx = await load_context(session, league)
    teams = ctx.team_map
    if league.format is LeagueFormat.GROUPS_KNOCKOUT:
        labels = sorted({t.group_label for t in ctx.teams if t.group_label})
        buckets: list[tuple[str | None, list[Team]]] = [
            (label, [t for t in ctx.teams if t.group_label == label]) for label in labels
        ]
        advance: int = ctx.settings.advance_per_group
    elif league.format is LeagueFormat.KNOCKOUT:
        buckets, advance = [], 0
    else:
        buckets, advance = [(None, ctx.teams)], 0

    groups = []
    for label, members in buckets:
        rows = build_table(ctx.rules, ctx.settings, members, ctx.matches)
        sets = ctx.rules.score_unit == "sets"
        games = league.sport in (Sport.TENNIS, Sport.PADEL)
        rallies = league.sport is Sport.VOLLEYBALL
        groups.append(
            StandingGroup(
                label=label,
                rows=[
                    StandingRow(
                        position=i,
                        team=team_brief(teams[r.team_id]),
                        played=r.played,
                        won=r.won,
                        drawn=r.drawn,
                        lost=r.lost,
                        scored=r.scored,
                        conceded=r.conceded,
                        diff=r.diff,
                        points=r.points,
                        sets_won=r.extras.sets_won if sets else None,
                        sets_lost=r.extras.sets_lost if sets else None,
                        games_won=r.extras.games_won if games else None,
                        games_lost=r.extras.games_lost if games else None,
                        rallies_won=r.extras.rallies_won if rallies else None,
                        rallies_lost=r.extras.rallies_lost if rallies else None,
                        form=r.form,
                        qualifies=i <= advance,
                    )
                    for i, r in enumerate(rows, start=1)
                ],
            )
        )
    return StandingsOut(sport=league.sport, groups=groups)


async def league_stats(session: AsyncSession, league_id: uuid.UUID, user: User | None) -> LeagueStatsOut:
    league = await get_visible_league(session, league_id, user)
    ctx = await load_context(session, league)
    totals = player_totals(ctx.rules, ctx.matches)
    team_of = ctx.player_team
    teams, players = ctx.team_map, ctx.player_map
    categories = []
    for category in ctx.rules.leader_categories:
        entries = [
            LeaderEntry(
                player_id=leader.player_id,
                player_name=players[leader.player_id].name,
                team=team_brief(teams[leader.team_id]),
                value=leader.value,
                games=leader.games,
                per_game=round(leader.value / leader.games, 1) if category.per_game and leader.games else None,
            )
            for leader in leaders(category, totals, team_of)
        ]
        categories.append(LeaderCategoryOut(key=category.key, entries=entries))
    played = [m for m in ctx.matches if m.status is MatchStatus.COMPLETED and m.home_score is not None]
    total = sum((m.home_score or 0) + (m.away_score or 0) for m in played if not (m.detail or {}).get("walkover"))
    counted = sum(1 for m in played if not (m.detail or {}).get("walkover"))
    suspended = [
        SuspensionOut(
            player_id=player_id,
            player_name=players[player_id].name,
            team=team_brief(teams[team_of[player_id]]),
            matches=count,
        )
        for player_id, count in _suspensions(ctx).items()
        if player_id in players
    ]
    return LeagueStatsOut(
        sport=league.sport,
        categories=categories,
        matches_played=len(played),
        total_scored=total,
        average_per_match=round(total / counted, 2) if counted else 0.0,
        suspended=suspended,
    )


async def team_detail(session: AsyncSession, team_id: uuid.UUID, user: User | None) -> TeamDetailOut:
    team = await session.get(Team, team_id)
    if team is None:
        raise NotFound("Team not found")
    try:
        league = await get_visible_league(session, team.league_id, user)
    except NotFound:
        raise NotFound("Team not found") from None
    ctx = await load_context(session, league)
    team = ctx.team_map[team_id]
    organizer = await is_organizer(session, league.id, user)
    totals = player_totals(ctx.rules, ctx.matches)
    banned = _suspensions(ctx)
    matches = [m for m in ctx.matches if team.id in (m.home_team_id, m.away_team_id)]
    matches.sort(key=lambda m: (m.stage is MatchStage.KNOCKOUT, m.round, m.bracket_index or 0))
    fields = await field_names(session, matches)
    teams = ctx.team_map
    base = team_out(team, organizer=organizer, viewer=user)
    players = []
    for p in sorted(team.players, key=lambda p: (p.number is None, p.number or 0, p.name)):
        total = totals.get(p.id)
        stats = dict(total.stats) if total else {}
        players.append(
            PlayerOut(
                id=p.id,
                name=p.name,
                number=p.number,
                position=p.position,
                suspended_matches=banned.get(p.id, 0),
                yellow_cards=stats.get("yellow_cards", 0),
                red_cards=stats.get("red_cards", 0),
                stats=stats,
                appearances=total.appearances if total else 0,
            )
        )
    return TeamDetailOut(
        **base.model_dump(),
        league_id=league.id,
        league_name=league.name,
        sport=league.sport,
        timezone=league.timezone,
        is_organizer=organizer,
        can_edit_players=organizer or manages(team, user),
        players=players,
        form=team_form(team.id, ctx.matches),
        matches=[match_out(m, teams, fields) for m in matches],
        is_following=await follows_team(session, team.id, user),
    )
