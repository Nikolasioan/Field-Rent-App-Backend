"""Who belongs to a league and with which role: invitations, the invite code, roles, leaving and removing.

Roles (see ``LeagueRole``):

- Main coordinators can do everything: change the league's settings, delete it, and invite people to
  become coordinators or main coordinators. A league can have several. A main coordinator can't take
  another main coordinator's role away, only their own, and the last one can't step down or leave
  until someone else is main coordinator.
- Coordinators run the competition (teams, fixtures, results, join requests, members). They can step
  down at any time, and a main coordinator can take their role away at any time.
- Members see the league (private leagues are visible only to members) and manage their own team.

People become members by accepting an invitation, by entering a private league's invite code, or when
their team's join request is approved. Raising someone's role is always an invitation they accept;
lowering it happens at once. A team someone brought in stays in the league when they go (its results
are part of the competition); the coordinators look after it from then on.
"""

import secrets
import uuid

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, Forbidden, NotFound
from app.core.time import utcnow
from app.modules.leagues.access import get_league, get_organized_league, is_member, role_of
from app.modules.leagues.follows import follow_quietly, unfollow_everything_in
from app.modules.leagues.models import (
    JoinRequest,
    JoinRequestStatus,
    League,
    LeagueFollow,
    LeagueInvite,
    LeagueMember,
    LeagueRole,
    Team,
    TeamFollow,
)
from app.modules.leagues.schemas import (
    InviteCodeOut,
    InviteCreate,
    InviteOut,
    LeagueInvitationOut,
    LeaguePreviewOut,
    MemberOut,
    MembersOut,
)
from app.modules.leagues.service import main_coordinator_names
from app.modules.notifications import events
from app.modules.users.models import User

MAX_MEMBERS = 300
MAX_OPEN_INVITES = 100
# No 0/O, 1/I/L: codes are read out loud and typed by hand.
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_CODE_LENGTH = 8


def normalize_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


async def _membership(session: AsyncSession, league_id: uuid.UUID, user_id: uuid.UUID) -> LeagueMember | None:
    return await session.scalar(
        select(LeagueMember)
        .where(LeagueMember.league_id == league_id, LeagueMember.user_id == user_id)
        .with_for_update()
    )


async def _main_count(session: AsyncSession, league_id: uuid.UUID) -> int:
    return (
        await session.scalar(
            select(func.count()).where(LeagueMember.league_id == league_id, LeagueMember.role == LeagueRole.MAIN)
        )
        or 0
    )


async def add_member(
    session: AsyncSession, league: League, user_id: uuid.UUID, role: LeagueRole = LeagueRole.MEMBER
) -> None:
    """Make someone a member, or raise their role (never lowers it). The league must be locked."""
    current = await _membership(session, league.id, user_id)
    if current is not None:
        if role.rank > current.role.rank:
            current.role = role
            current.role_since = utcnow()
        return
    count = await session.scalar(select(func.count()).where(LeagueMember.league_id == league.id)) or 0
    if count >= MAX_MEMBERS:
        raise Conflict(f"A league can have up to {MAX_MEMBERS} members", code="member_limit")
    await session.execute(
        insert(LeagueMember).values(league_id=league.id, user_id=user_id, role=role).on_conflict_do_nothing()
    )


async def _drop_member(session: AsyncSession, league: League, user_id: uuid.UUID) -> None:
    await session.execute(
        delete(LeagueMember).where(LeagueMember.league_id == league.id, LeagueMember.user_id == user_id)
    )
    # Their team stays in the competition; the coordinators look after its players from now on.
    await session.execute(
        update(Team).where(Team.league_id == league.id, Team.manager_id == user_id).values(manager_id=None)
    )
    if not league.is_public:
        await unfollow_everything_in(session, league.id, user_id)


# ---------------------------------------------------------------- running the league


async def list_members(session: AsyncSession, league_id: uuid.UUID, user: User) -> MembersOut:
    league = await get_organized_league(session, league_id, user, for_update=False)
    my_role = await role_of(session, league.id, user)
    assert my_role is not None
    rows = (
        await session.execute(
            select(User.id, User.full_name, User.email, LeagueMember.role, LeagueMember.created_at)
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
    members = [
        MemberOut(
            user_id=row.id,
            name=row.full_name,
            role=row.role,
            teams=sorted(teams.get(row.id, [])),
            joined_at=row.created_at,
        )
        for row in rows
    ]
    members.sort(key=lambda m: -m.role.rank)  # main coordinators, then coordinators, then members
    # Offers of a bigger role to people already in the league show their name, never their email.
    in_league = {row.email.lower(): row for row in rows}
    sent = []
    for i in invites:
        member = in_league.get(i.email)
        if member is None:
            sent.append(InviteOut(id=i.id, email=i.email, role=i.role, created_at=i.created_at))
        else:
            sent.append(
                InviteOut(
                    id=i.id,
                    email=None,
                    user_id=member.id,
                    name=member.full_name,
                    role=i.role,
                    created_at=i.created_at,
                )
            )
    return MembersOut(
        my_role=my_role,
        members=members,
        invites=sent,
        invite_code=league.invite_code,
    )


def _require_private(league: League) -> None:
    if league.is_public:
        raise Conflict("Invitations are for private leagues; anyone can already open this one", code="league_public")


def _sent(item: LeagueInvite, member: User | None) -> InviteOut:
    """An invitation as coordinators see it: someone already in the league by name, never by email."""
    if member is not None:
        return InviteOut(
            id=item.id, email=None, user_id=member.id, name=member.full_name, role=item.role, created_at=item.created_at
        )
    return InviteOut(id=item.id, email=item.email, role=item.role, created_at=item.created_at)


async def invite(session: AsyncSession, league_id: uuid.UUID, user: User, data: InviteCreate) -> InviteOut:
    """Invite someone to join a private league, or to become a coordinator or main coordinator.

    By email the answer never says whether an account uses that address. By member id (to make an
    existing member a coordinator) the member must belong to the league.
    """
    league = await get_organized_league(session, league_id, user)
    my_role = await role_of(session, league.id, user)
    if data.role is LeagueRole.MEMBER:
        _require_private(league)
    elif my_role is not LeagueRole.MAIN:
        raise Forbidden("Only a main coordinator can invite coordinators", code="main_coordinator_only")

    invitee: User | None
    if data.user_id is not None:
        invitee = await session.get(User, data.user_id)
        if invitee is None or not invitee.is_active or not await is_member(session, league.id, invitee):
            raise NotFound("Member not found")
        email = invitee.email
    else:
        assert data.email is not None
        email = data.email
        invitee = await session.scalar(select(User).where(User.email == email, User.is_active.is_(True)))
    if email == user.email:
        raise Conflict("You are already in this league", code="invite_self")
    if invitee is not None:
        current = await role_of(session, league.id, invitee)
        if current is not None and current.rank >= data.role.rank:
            raise Conflict("This person already has this role", code="already_member")

    existing = await session.scalar(
        select(LeagueInvite).where(LeagueInvite.league_id == league.id, LeagueInvite.email == email).with_for_update()
    )
    if existing is not None:
        if data.role.rank > existing.role.rank:
            existing.role = data.role
            await session.flush()
            if invitee is not None and invitee.email_verified:
                await events.league_invited(session, league, existing, invitee.id, user)
        return _sent(existing, invitee if data.user_id else None)
    open_invites = await session.scalar(select(func.count()).where(LeagueInvite.league_id == league.id)) or 0
    if open_invites >= MAX_OPEN_INVITES:
        raise Conflict(f"Up to {MAX_OPEN_INVITES} invitations can wait for an answer", code="invite_limit")
    item = LeagueInvite(league_id=league.id, email=email, role=data.role, invited_by_id=user.id)
    session.add(item)
    await session.flush()
    await session.refresh(item)
    if invitee is not None and invitee.email_verified:
        await events.league_invited(session, league, item, invitee.id, user)
    return _sent(item, invitee if data.user_id else None)


async def cancel_invite(session: AsyncSession, invite_id: uuid.UUID, user: User) -> None:
    """Coordinators take back member invitations; coordinator invitations are a main coordinator's."""
    item = await session.get(LeagueInvite, invite_id)
    if item is None:
        raise NotFound("Invitation not found")
    try:
        await get_organized_league(session, item.league_id, user, main=item.role.runs_league)
    except NotFound:
        raise NotFound("Invitation not found") from None
    await session.delete(item)
    await events.league_invite_withdrawn(session, item.id)
    await session.flush()


async def change_role(
    session: AsyncSession, league_id: uuid.UUID, member_id: uuid.UUID, user: User, role: LeagueRole
) -> None:
    """Lower a role: step down yourself, or (main coordinators) take a coordinator's role away."""
    league = await get_league(session, league_id, for_update=True)
    my_role = await role_of(session, league.id, user)
    if my_role is None:
        raise NotFound("League not found")
    target = await _membership(session, league.id, member_id)
    if target is None:
        raise NotFound("Member not found")
    if role.rank >= target.role.rank:
        raise Conflict("To give someone more rights, send them an invitation", code="not_a_step_down")
    if member_id != user.id:
        if my_role is not LeagueRole.MAIN:
            raise Forbidden("Only a main coordinator can change roles", code="main_coordinator_only")
        if target.role is LeagueRole.MAIN:
            raise Forbidden("Main coordinators can only step down themselves", code="cannot_change_main")
    elif target.role is LeagueRole.MAIN and await _main_count(session, league.id) <= 1:
        raise Conflict("Make someone else main coordinator first", code="last_main_coordinator")
    target.role = role
    target.role_since = utcnow()
    await session.flush()
    if member_id == user.id:
        await events.coordinators_changed(session, league, user, "stepped_down", role.value)
    else:
        await events.coordinator_role_removed(session, league, member_id, user)


async def remove_member(session: AsyncSession, league_id: uuid.UUID, member_id: uuid.UUID, user: User) -> None:
    """Take someone out of the league. Coordinators remove members; main coordinators also coordinators.
    Nobody removes a main coordinator; they step down themselves."""
    if member_id == user.id:
        await leave(session, league_id, user)
        return
    league = await get_organized_league(session, league_id, user)
    my_role = await role_of(session, league.id, user)
    target = await _membership(session, league.id, member_id)
    if target is None:
        raise NotFound("Member not found")
    if target.role is LeagueRole.MAIN:
        raise Forbidden("Main coordinators can only step down themselves", code="cannot_change_main")
    if target.role is LeagueRole.COORDINATOR and my_role is not LeagueRole.MAIN:
        raise Forbidden("Only a main coordinator can remove a coordinator", code="main_coordinator_only")
    await _drop_member(session, league, member_id)
    await session.flush()
    await events.member_removed(session, league, member_id)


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


async def _team_count(session: AsyncSession, league_id: uuid.UUID) -> int:
    return await session.scalar(select(func.count()).where(Team.league_id == league_id)) or 0


async def my_invitations(session: AsyncSession, user: User) -> list[LeagueInvitationOut]:
    """Invitations to the person's confirmed email that they have not answered yet."""
    if not user.email_verified:
        return []
    rows = (
        await session.execute(
            select(LeagueInvite, League)
            .join(League, League.id == LeagueInvite.league_id)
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
            organizer_name=await main_coordinator_names(session, row.League.id),
            team_count=counts.get(row.League.id, 0),
            role=row.LeagueInvite.role,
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
    before = await role_of(session, league.id, user)
    await add_member(session, league, user.id, item.role)
    await session.delete(item)
    await follow_quietly(session, user.id, league_id=league.id)
    await session.flush()
    # A new member stays quiet; a new coordinator is news for the main coordinators.
    if item.role.runs_league and (before is None or before.rank < item.role.rank):
        await events.coordinators_changed(session, league, user, "joined", item.role.value)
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
        raise NotFound("This code doesn't open any league", code="invalid_invite_code")
    return league


async def preview_code(session: AsyncSession, code: str, user: User) -> LeaguePreviewOut:
    league = await _league_by_code(session, code)
    return LeaguePreviewOut(
        league_id=league.id,
        league_name=league.name,
        season=league.season,
        sport=league.sport,
        organizer_name=await main_coordinator_names(session, league.id),
        team_count=await _team_count(session, league.id),
        already_member=await is_member(session, league.id, user),
    )


async def join_by_code(session: AsyncSession, code: str, user: User) -> uuid.UUID:
    league = await _league_by_code(session, code)
    league = await get_league(session, league.id, for_update=True)
    await add_member(session, league, user.id)
    # A member invitation to the same league is answered by joining; a coordinator one stays open.
    await session.execute(
        delete(LeagueInvite).where(
            LeagueInvite.league_id == league.id,
            LeagueInvite.email == user.email,
            LeagueInvite.role == LeagueRole.MEMBER,
        )
    )
    await follow_quietly(session, user.id, league_id=league.id)
    await session.flush()
    return league.id


async def leave(session: AsyncSession, league_id: uuid.UUID, user: User) -> None:
    league = await get_league(session, league_id, for_update=True)
    membership = await _membership(session, league.id, user.id)
    if membership is None:
        raise NotFound("League not found")
    if membership.role is LeagueRole.MAIN and await _main_count(session, league.id) <= 1:
        raise Conflict("Make someone else main coordinator first", code="last_main_coordinator")
    await _drop_member(session, league, user.id)
    await session.flush()
    # A member leaving stays quiet; a coordinator leaving is news for the main coordinators.
    if membership.role.runs_league:
        await events.coordinators_changed(session, league, user, "left", membership.role.value)


# ---------------------------------------------------------------- accounts going away


async def leagues_needing_successor(session: AsyncSession, user: User) -> list[League]:
    """Leagues where this person is the only main coordinator: they can't go until someone takes over."""
    mine = select(LeagueMember.league_id).where(LeagueMember.user_id == user.id, LeagueMember.role == LeagueRole.MAIN)
    others = select(LeagueMember.league_id).where(LeagueMember.role == LeagueRole.MAIN, LeagueMember.user_id != user.id)
    return list(
        (
            await session.scalars(
                select(League).where(League.id.in_(mine), League.id.not_in(others)).order_by(League.name)
            )
        ).all()
    )


async def release_user(session: AsyncSession, user: User) -> None:
    """Take an account that is going away out of every league, and drop everything it followed.

    Other main coordinators hear that a main coordinator left. If a league is left with no main
    coordinator at all (an account removed without the usual checks, such as by an administrator),
    its longest-serving coordinator is offered the role as an invitation.
    """
    memberships = (await session.scalars(select(LeagueMember).where(LeagueMember.user_id == user.id))).all()
    for membership in memberships:
        league = await get_league(session, membership.league_id, for_update=True)
        was_main = membership.role is LeagueRole.MAIN
        await _drop_member(session, league, user.id)
        await session.flush()
        if was_main:
            await events.coordinator_left(session, league, user)
            await _ensure_main(session, league)
    await session.execute(delete(LeagueInvite).where(LeagueInvite.email == user.email))
    await session.execute(
        delete(JoinRequest).where(JoinRequest.user_id == user.id, JoinRequest.status == JoinRequestStatus.PENDING)
    )
    # Following is personal: nothing about the leagues and teams they followed is kept.
    await session.execute(delete(LeagueFollow).where(LeagueFollow.user_id == user.id))
    await session.execute(delete(TeamFollow).where(TeamFollow.user_id == user.id))
    await session.flush()


async def _ensure_main(session: AsyncSession, league: League) -> None:
    if await _main_count(session, league.id) > 0:
        return
    successor = await session.scalar(
        select(User)
        .join(LeagueMember, LeagueMember.user_id == User.id)
        .where(
            LeagueMember.league_id == league.id,
            LeagueMember.role == LeagueRole.COORDINATOR,
            User.is_active.is_(True),
        )
        .order_by(LeagueMember.role_since, LeagueMember.created_at)
        .limit(1)
    )
    if successor is None:
        return  # nobody to ask: the league stays as it is, readable by its members
    offer = await session.scalar(
        select(LeagueInvite).where(LeagueInvite.league_id == league.id, LeagueInvite.email == successor.email)
    )
    if offer is None:
        offer = LeagueInvite(league_id=league.id, email=successor.email, role=LeagueRole.MAIN)
        session.add(offer)
    else:
        offer.role = LeagueRole.MAIN
    await session.flush()
    await session.refresh(offer)
    await events.league_invited(session, league, offer, successor.id, None)
