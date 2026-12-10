"""Who belongs to a league: invitations by email, the invite code, leaving and removing members.

A private league can be read only by its organizer and members. People become members by accepting
an invitation, by entering the league's invite code, or when the organizer approves their team's join
request (public leagues). Members may leave at any time; the organizer may remove them at any time.
A team they brought in stays in the league (its results are part of the competition), the organizer
just looks after it from then on.
"""

import secrets
import uuid

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.modules.leagues.access import get_league, get_organized_league, is_member, is_organizer
from app.modules.leagues.follows import follow_quietly, unfollow_everything_in
from app.modules.leagues.models import League, LeagueInvite, LeagueMember, Team
from app.modules.leagues.schemas import (
    InviteCodeOut,
    InviteOut,
    LeagueInvitationOut,
    LeaguePreviewOut,
    MemberOut,
    MembersOut,
)
from app.modules.notifications import events
from app.modules.users.models import User

MAX_MEMBERS = 300
MAX_OPEN_INVITES = 100
# No 0/O, 1/I/L: codes are read out loud and typed by hand.
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_CODE_LENGTH = 8


def normalize_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


async def _member_count(session: AsyncSession, league_id: uuid.UUID) -> int:
    return await session.scalar(select(func.count()).where(LeagueMember.league_id == league_id)) or 0


async def add_member(session: AsyncSession, league: League, user_id: uuid.UUID) -> None:
    """Make someone a member (idempotent). The league must be locked by the caller."""
    if league.organizer_id == user_id:
        return
    exists = await session.scalar(
        select(LeagueMember.user_id).where(LeagueMember.league_id == league.id, LeagueMember.user_id == user_id)
    )
    if exists is not None:
        return
    if await _member_count(session, league.id) >= MAX_MEMBERS:
        raise Conflict(f"A league can have up to {MAX_MEMBERS} members", code="member_limit")
    await session.execute(insert(LeagueMember).values(league_id=league.id, user_id=user_id).on_conflict_do_nothing())


async def _drop_member(session: AsyncSession, league: League, user_id: uuid.UUID) -> None:
    deleted = await session.execute(
        delete(LeagueMember).where(LeagueMember.league_id == league.id, LeagueMember.user_id == user_id)
    )
    if deleted.rowcount == 0:  # type: ignore[attr-defined]
        raise NotFound("Member not found")
    # Their team stays in the competition; the organizer looks after its players from now on.
    await session.execute(
        update(Team).where(Team.league_id == league.id, Team.manager_id == user_id).values(manager_id=None)
    )
    if not league.is_public:
        await unfollow_everything_in(session, league.id, user_id)


# ---------------------------------------------------------------- organizer


async def list_members(session: AsyncSession, league_id: uuid.UUID, user: User) -> MembersOut:
    league = await get_organized_league(session, league_id, user, for_update=False)
    rows = (
        await session.execute(
            select(User.id, User.full_name, LeagueMember.created_at)
            .join(LeagueMember, LeagueMember.user_id == User.id)
            .where(LeagueMember.league_id == league.id)
            .order_by(LeagueMember.created_at)
        )
    ).all()
    managed = (
        await session.execute(
            select(Team.manager_id, Team.name).where(Team.league_id == league.id, Team.manager_id.is_not(None))
        )
    ).all()
    teams: dict[uuid.UUID, list[str]] = {}
    for manager_id, name in managed:
        if manager_id is not None:
            teams.setdefault(manager_id, []).append(name)
    invites = (
        await session.scalars(
            select(LeagueInvite).where(LeagueInvite.league_id == league.id).order_by(LeagueInvite.created_at.desc())
        )
    ).all()
    return MembersOut(
        members=[
            MemberOut(user_id=row.id, name=row.full_name, teams=sorted(teams.get(row.id, [])), joined_at=row.created_at)
            for row in rows
        ],
        invites=[InviteOut(id=i.id, email=i.email, created_at=i.created_at) for i in invites],
        invite_code=league.invite_code,
    )


def _require_private(league: League) -> None:
    if league.is_public:
        raise Conflict("Invitations are for private leagues; anyone can already open this one", code="league_public")


async def invite(session: AsyncSession, league_id: uuid.UUID, user: User, email: str) -> InviteOut:
    """Invite by email. The answer never says whether an account uses that address."""
    league = await get_organized_league(session, league_id, user)
    _require_private(league)
    if email == user.email:
        raise Conflict("You organize this league already", code="invite_self")
    invitee = await session.scalar(select(User).where(User.email == email, User.is_active.is_(True)))
    if invitee is not None and await is_member(session, league.id, invitee):
        raise Conflict("This person is already a member", code="already_member")
    existing = await session.scalar(
        select(LeagueInvite).where(LeagueInvite.league_id == league.id, LeagueInvite.email == email)
    )
    if existing is not None:
        return InviteOut(id=existing.id, email=existing.email, created_at=existing.created_at)
    open_invites = await session.scalar(select(func.count()).where(LeagueInvite.league_id == league.id)) or 0
    if open_invites >= MAX_OPEN_INVITES:
        raise Conflict(f"Up to {MAX_OPEN_INVITES} invitations can wait for an answer", code="invite_limit")
    item = LeagueInvite(league_id=league.id, email=email, invited_by_id=user.id)
    session.add(item)
    await session.flush()
    await session.refresh(item)
    if invitee is not None and invitee.email_verified:
        await events.league_invited(session, league, item, invitee.id, user)
    return InviteOut(id=item.id, email=item.email, created_at=item.created_at)


async def cancel_invite(session: AsyncSession, invite_id: uuid.UUID, user: User) -> None:
    item = await session.get(LeagueInvite, invite_id)
    league = await session.get(League, item.league_id) if item is not None else None
    if item is None or league is None or not is_organizer(league, user):
        raise NotFound("Invitation not found")
    await session.delete(item)
    await events.league_invite_withdrawn(session, item.id)
    await session.flush()


async def remove_member(session: AsyncSession, league_id: uuid.UUID, member_id: uuid.UUID, user: User) -> None:
    league = await get_organized_league(session, league_id, user)
    await _drop_member(session, league, member_id)
    await session.flush()


async def reset_code(session: AsyncSession, league_id: uuid.UUID, user: User) -> InviteCodeOut:
    """A fresh code; the old one stops working at once."""
    league = await get_organized_league(session, league_id, user)
    _require_private(league)
    for _ in range(10):
        code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))
        if await session.scalar(select(League.id).where(League.invite_code == code)) is None:
            league.invite_code = code
            await session.flush()
            return InviteCodeOut(invite_code=code)
    raise Conflict("Try again", code="code_collision")  # pragma: no cover - 31^8 codes


async def disable_code(session: AsyncSession, league_id: uuid.UUID, user: User) -> InviteCodeOut:
    league = await get_organized_league(session, league_id, user)
    league.invite_code = None
    await session.flush()
    return InviteCodeOut(invite_code=None)


# ---------------------------------------------------------------- the invited person


async def _organizer_name(session: AsyncSession, league: League) -> str:
    organizer = await session.get(User, league.organizer_id)
    return organizer.full_name if organizer else ""


async def _team_count(session: AsyncSession, league_id: uuid.UUID) -> int:
    return await session.scalar(select(func.count()).where(Team.league_id == league_id)) or 0


async def my_invitations(session: AsyncSession, user: User) -> list[LeagueInvitationOut]:
    """Invitations to the person's confirmed email that they have not answered yet."""
    if not user.email_verified:
        return []
    rows = (
        await session.execute(
            select(LeagueInvite, League, User.full_name)
            .join(League, League.id == LeagueInvite.league_id)
            .join(User, User.id == League.organizer_id)
            .where(LeagueInvite.email == user.email)
            .order_by(LeagueInvite.created_at.desc())
            .limit(50)
        )
    ).all()
    counts = dict(
        (
            await session.execute(
                select(Team.league_id, func.count())
                .where(Team.league_id.in_([row.League.id for row in rows]))
                .group_by(Team.league_id)
            )
        ).all()
    )
    return [
        LeagueInvitationOut(
            id=row.LeagueInvite.id,
            league_id=row.League.id,
            league_name=row.League.name,
            season=row.League.season,
            sport=row.League.sport,
            organizer_name=row.full_name,
            team_count=counts.get(row.League.id, 0),
            created_at=row.LeagueInvite.created_at,
        )
        for row in rows
    ]


async def _my_invite(session: AsyncSession, invite_id: uuid.UUID, user: User) -> LeagueInvite:
    item = await session.get(LeagueInvite, invite_id)
    if item is None or not user.email_verified or item.email != user.email:
        raise NotFound("Invitation not found")
    return item


async def accept_invitation(session: AsyncSession, invite_id: uuid.UUID, user: User) -> uuid.UUID:
    item = await _my_invite(session, invite_id, user)
    league = await get_league(session, item.league_id, for_update=True)
    await add_member(session, league, user.id)
    await session.delete(item)
    await follow_quietly(session, user.id, league_id=league.id)
    await session.flush()
    return league.id


async def decline_invitation(session: AsyncSession, invite_id: uuid.UUID, user: User) -> None:
    item = await _my_invite(session, invite_id, user)
    await session.delete(item)
    await session.flush()


async def _league_by_code(session: AsyncSession, code: str) -> League:
    normalized = normalize_code(code)
    league = None
    if len(normalized) == _CODE_LENGTH:
        league = await session.scalar(select(League).where(League.invite_code == normalized))
    if league is None or league.is_public:
        raise NotFound("This code doesn't open any league", code="invalid_code")
    return league


async def preview_code(session: AsyncSession, code: str, user: User) -> LeaguePreviewOut:
    league = await _league_by_code(session, code)
    return LeaguePreviewOut(
        league_id=league.id,
        league_name=league.name,
        season=league.season,
        sport=league.sport,
        organizer_name=await _organizer_name(session, league),
        team_count=await _team_count(session, league.id),
        already_member=is_organizer(league, user) or await is_member(session, league.id, user),
    )


async def join_by_code(session: AsyncSession, code: str, user: User) -> uuid.UUID:
    league = await _league_by_code(session, code)
    league = await get_league(session, league.id, for_update=True)
    await add_member(session, league, user.id)
    # An invitation to the same league is answered by joining.
    await session.execute(
        delete(LeagueInvite).where(LeagueInvite.league_id == league.id, LeagueInvite.email == user.email)
    )
    await follow_quietly(session, user.id, league_id=league.id)
    await session.flush()
    return league.id


async def leave(session: AsyncSession, league_id: uuid.UUID, user: User) -> None:
    league = await get_league(session, league_id, for_update=True)
    if not await is_member(session, league.id, user):
        raise NotFound("League not found")
    await _drop_member(session, league, user.id)
    await session.flush()
