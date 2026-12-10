"""Joining leagues: join requests for public leagues, invitations and codes for private ones,
leaving and removing members, and who may read a private league."""

from typing import Any

from httpx import AsyncClient
from sqlalchemy import select

from app.core.database import SessionFactory
from app.modules.notifications.models import Notification
from tests.conftest import API, register
from tests.test_leagues import make_league, schedule


async def notifications_of(user_id: str, kind: str) -> list[Notification]:
    async with SessionFactory() as session:
        rows = await session.scalars(
            select(Notification).where(Notification.user_id == user_id, Notification.type == kind)
        )
        return list(rows.all())


def request_body(**extra: Any) -> dict[str, Any]:
    return {
        "team_name": "Night Owls",
        "short_name": "OWL",
        "color": "#123456",
        "contact_phone": "+30 690 111 2222",
        "message": "We play every Sunday",
        "players": [{"name": "Nikos", "number": 9}, {"name": "Maria", "number": 10, "position": "FW"}],
        **extra,
    }


async def test_join_requests_flow(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    fan = await register(client)
    fh = fan["headers"]
    league = await make_league(client, h, teams=2)
    lid = league["id"]
    url = f"{API}/leagues/{lid}/join-requests"

    # Off by default.
    resp = await client.post(url, headers=fh, json=request_body())
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "requests_closed"
    detail = (await client.get(f"{API}/leagues/{lid}", headers=fh)).json()
    assert detail["accepts_requests"] is False and detail["can_request"] is False

    await client.patch(f"{API}/leagues/{lid}", headers=h, json={"accepts_requests": True})
    detail = (await client.get(f"{API}/leagues/{lid}", headers=fh)).json()
    assert detail["accepts_requests"] is True and detail["can_request"] is True
    assert (await client.get(f"{API}/leagues/{lid}")).json()["can_request"] is False  # guests sign in first

    # Validation: duplicate shirt numbers, a team name already taken, the organizer themself.
    bad = request_body(players=[{"name": "A", "number": 7}, {"name": "B", "number": 7}])
    assert (await client.post(url, headers=fh, json=bad)).status_code == 422
    resp = await client.post(url, headers=fh, json=request_body(team_name="team 1"))
    assert resp.json()["error"]["code"] == "team_exists"
    assert (await client.post(url, headers=h, json=request_body())).json()["error"]["code"] == "organizer"
    unverified = await register(client, verified=False)
    assert (await client.post(url, headers=unverified["headers"], json=request_body())).status_code == 403

    resp = await client.post(url, headers=fh, json=request_body())
    assert resp.status_code == 201, resp.text
    request = resp.json()
    assert request["status"] == "pending"
    assert (await client.post(url, headers=fh, json=request_body())).json()["error"]["code"] == "request_pending"
    detail = (await client.get(f"{API}/leagues/{lid}", headers=fh)).json()
    assert detail["my_request"]["status"] == "pending" and detail["can_request"] is False
    assert len(await notifications_of(org["user"]["id"], "league_join_request")) == 1

    # Only the organizer sees and answers requests.
    assert (await client.get(url, headers=fh)).status_code == 404
    listed = (await client.get(url, headers=h)).json()
    assert [r["team_name"] for r in listed] == ["Night Owls"]
    assert listed[0]["applicant_name"] == "Test User" and len(listed[0]["players"]) == 2
    assert (await client.get(f"{API}/leagues/{lid}", headers=h)).json()["pending_requests"] == 1
    assert (await client.post(f"{API}/league-join-requests/{request['id']}/approve", headers=fh)).status_code == 404

    # Switching requests off keeps the waiting ones answerable.
    await client.patch(f"{API}/leagues/{lid}", headers=h, json={"accepts_requests": False})
    resp = await client.post(f"{API}/league-join-requests/{request['id']}/approve", headers=h)
    assert resp.status_code == 200 and resp.json()["status"] == "approved", resp.text
    resp = await client.post(f"{API}/league-join-requests/{request['id']}/approve", headers=h)
    assert resp.json()["error"]["code"] == "request_answered"

    # The team is in, with its players, managed by the applicant who is now a member.
    detail = (await client.get(f"{API}/leagues/{lid}", headers=fh)).json()
    assert detail["is_member"] is True
    owls = next(t for t in detail["teams"] if t["name"] == "Night Owls")
    assert owls["managed_by_me"] is True and owls["player_count"] == 2
    assert owls["contact_phone"] == "+30 690 111 2222"  # their own team's phone
    mine = (await client.get(f"{API}/leagues", params={"mine": True}, headers=fh)).json()
    assert [i["id"] for i in mine["items"]] == [lid] and mine["items"][0]["is_member"] is True
    answered = await notifications_of(fan["user"]["id"], "league_join_answered")
    assert answered and answered[0].data["approved"] is True

    # The manager keeps their own roster, and only theirs.
    team = (await client.get(f"{API}/league-teams/{owls['id']}", headers=fh)).json()
    assert team["can_edit_players"] is True
    resp = await client.post(f"{API}/league-teams/{owls['id']}/players", headers=fh, json={"name": "Kostas"})
    assert resp.status_code == 201
    assert (await client.patch(f"{API}/league-players/{resp.json()['id']}", headers=fh, json={"number": 4})).is_success
    other_team = league["team_list"][0]["id"]
    assert (
        await client.post(f"{API}/league-teams/{other_team}/players", headers=fh, json={"name": "X"})
    ).status_code == 404
    assert (
        await client.patch(f"{API}/league-teams/{owls['id']}", headers=fh, json={"name": "Renamed"})
    ).status_code == 404
    assert (await client.get(f"{API}/league-teams/{owls['id']}", headers=h)).json()["can_edit_players"] is True

    # One team per person per league.
    await client.patch(f"{API}/leagues/{lid}", headers=h, json={"accepts_requests": True})
    resp = await client.post(url, headers=fh, json=request_body(team_name="Second"))
    assert resp.json()["error"]["code"] == "already_in_league"

    # Decline with a reason; the applicant can try again later, or withdraw while it waits.
    other = await register(client)
    oh = other["headers"]
    first = (await client.post(url, headers=oh, json=request_body(team_name="Late"))).json()
    resp = await client.post(
        f"{API}/league-join-requests/{first['id']}/decline", headers=h, json={"reason": "League is full"}
    )
    assert resp.json()["status"] == "declined"
    detail = (await client.get(f"{API}/leagues/{lid}", headers=oh)).json()
    assert detail["my_request"]["decline_reason"] == "League is full" and detail["can_request"] is True
    again = (await client.post(url, headers=oh, json=request_body(team_name="Late"))).json()
    assert (await client.delete(f"{API}/league-join-requests/{again['id']}", headers=h)).status_code == 404
    assert (await client.delete(f"{API}/league-join-requests/{again['id']}", headers=oh)).status_code == 204
    assert (await client.get(url, headers=h)).json() == []

    # Once the fixtures are drawn nobody else can come in, and waiting requests can't be approved.
    waiting = (await client.post(url, headers=oh, json=request_body(team_name="Latecomers"))).json()
    await schedule(client, h, lid)
    detail = (await client.get(f"{API}/leagues/{lid}", headers=oh)).json()
    assert detail["join_closed"] == "schedule" and detail["can_request"] is False
    resp = await client.post(f"{API}/league-join-requests/{waiting['id']}/approve", headers=h)
    assert resp.json()["error"]["code"] == "schedule_exists"
    third = await register(client)
    resp = await client.post(url, headers=third["headers"], json=request_body(team_name="Nope"))
    assert resp.json()["error"]["code"] == "schedule_exists"


async def test_private_league_invitations(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    friend = await register(client)
    fh = friend["headers"]
    stranger = await register(client)
    sh = stranger["headers"]
    league = await make_league(client, h, teams=2, is_public=False)
    lid = league["id"]

    # The invited person can't open the league before accepting.
    assert (await client.get(f"{API}/leagues/{lid}", headers=fh)).status_code == 404

    # Inviting: only the organizer, only for private leagues, the same answer whether or not an
    # account uses the address.
    resp = await client.post(f"{API}/leagues/{lid}/invites", headers=h, json={"email": friend["email"].upper()})
    assert resp.status_code == 201 and resp.json()["email"] == friend["email"]
    resp = await client.post(f"{API}/leagues/{lid}/invites", headers=h, json={"email": "nobody@example.com"})
    assert resp.status_code == 201
    again = await client.post(f"{API}/leagues/{lid}/invites", headers=h, json={"email": friend["email"]})
    assert again.status_code == 201  # idempotent
    resp = await client.post(f"{API}/leagues/{lid}/invites", headers=sh, json={"email": stranger["email"]})
    assert resp.status_code == 404
    assert (
        await client.post(f"{API}/leagues/{lid}/invites", headers=h, json={"email": org["email"]})
    ).status_code == 409
    assert len(await notifications_of(friend["user"]["id"], "league_invite")) == 1

    # Only the invited person sees and answers it.
    invitations = (await client.get(f"{API}/league-invites", headers=fh)).json()
    assert [i["league_name"] for i in invitations] == ["Sunday League"]
    invite_id = invitations[0]["id"]
    assert (await client.get(f"{API}/league-invites", headers=sh)).json() == []
    assert (await client.post(f"{API}/league-invites/{invite_id}/accept", headers=sh)).status_code == 404

    resp = await client.post(f"{API}/league-invites/{invite_id}/accept", headers=fh)
    assert resp.status_code == 200, resp.text
    assert resp.json()["is_member"] is True and resp.json()["is_following"] is True
    assert (await client.get(f"{API}/league-invites", headers=fh)).json() == []
    assert (await client.get(f"{API}/leagues/{lid}/standings", headers=fh)).status_code == 200
    mine = (await client.get(f"{API}/leagues", params={"mine": True}, headers=fh)).json()
    assert [i["id"] for i in mine["items"]] == [lid]
    members = (await client.get(f"{API}/leagues/{lid}/members", headers=h)).json()
    assert [m["user_id"] for m in members["members"]] == [friend["user"]["id"]]
    assert [i["email"] for i in members["invites"]] == ["nobody@example.com"]
    assert (await client.get(f"{API}/leagues/{lid}/members", headers=fh)).status_code == 404

    # Members read but never write.
    assert (await client.patch(f"{API}/leagues/{lid}", headers=fh, json={"name": "Mine"})).status_code == 404
    team = league["team_list"][0]["id"]
    assert (await client.post(f"{API}/league-teams/{team}/players", headers=fh, json={"name": "X"})).status_code == 404
    await client.put(f"{API}/league-teams/{team}/follow", headers=fh)

    # The organizer removes them: access and notifications stop at once.
    assert (await client.delete(f"{API}/leagues/{lid}/members/{friend['user']['id']}", headers=fh)).status_code == 404
    assert (await client.delete(f"{API}/leagues/{lid}/members/{friend['user']['id']}", headers=h)).status_code == 204
    assert (await client.get(f"{API}/leagues/{lid}", headers=fh)).status_code == 404
    assert (await client.get(f"{API}/leagues", params={"mine": True}, headers=fh)).json()["items"] == []
    async with SessionFactory() as session:
        from app.modules.leagues.models import LeagueFollow, TeamFollow

        assert (await session.scalars(select(LeagueFollow).where(LeagueFollow.league_id == lid))).all() == []
        assert (await session.scalars(select(TeamFollow).where(TeamFollow.team_id == team))).all() == []

    # A cancelled invitation can't be accepted; a declined one disappears.
    resp = await client.post(f"{API}/leagues/{lid}/invites", headers=h, json={"email": stranger["email"]})
    pending = resp.json()["id"]
    assert (await client.delete(f"{API}/league-invites/{pending}", headers=sh)).status_code == 404
    assert (await client.delete(f"{API}/league-invites/{pending}", headers=h)).status_code == 204
    assert (await client.post(f"{API}/league-invites/{pending}/accept", headers=sh)).status_code == 404
    resp = await client.post(f"{API}/leagues/{lid}/invites", headers=h, json={"email": stranger["email"]})
    assert (await client.post(f"{API}/league-invites/{resp.json()['id']}/decline", headers=sh)).status_code == 204
    assert (await client.get(f"{API}/league-invites", headers=sh)).json() == []

    # An unconfirmed account never sees invitations to the address it claims.
    squatter = await register(client, verified=False)
    await client.post(f"{API}/leagues/{lid}/invites", headers=h, json={"email": squatter["email"]})
    assert (await client.get(f"{API}/league-invites", headers=squatter["headers"])).json() == []

    # Public leagues don't need invitations.
    public = await make_league(client, h, teams=0)
    resp = await client.post(f"{API}/leagues/{public['id']}/invites", headers=h, json={"email": friend["email"]})
    assert resp.json()["error"]["code"] == "league_public"


async def test_invite_code_and_leaving(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    friend = await register(client)
    fh = friend["headers"]
    league = await make_league(client, h, teams=2, is_public=False)
    lid = league["id"]

    assert (await client.post(f"{API}/leagues/{lid}/invite-code", headers=fh)).status_code == 404
    code = (await client.post(f"{API}/leagues/{lid}/invite-code", headers=h)).json()["invite_code"]
    assert len(code) == 8
    assert (await client.get(f"{API}/leagues/{lid}", headers=h)).json()["invite_code"] == code

    # Typed by hand: lower case and a dash are fine.
    typed = f"{code[:4].lower()}-{code[4:]}"
    preview = (await client.post(f"{API}/league-invites/code/preview", headers=fh, json={"code": typed})).json()
    assert preview["league_id"] == lid and preview["already_member"] is False
    resp = await client.post(f"{API}/league-invites/code/preview", headers=fh, json={"code": "ZZZZ-ZZZZ"})
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "invalid_code"
    assert (await client.post(f"{API}/league-invites/code/join", json={"code": code})).status_code == 401

    resp = await client.post(f"{API}/league-invites/code/join", headers=fh, json={"code": typed})
    assert resp.status_code == 200 and resp.json()["is_member"] is True
    # Joining twice changes nothing.
    assert (await client.post(f"{API}/league-invites/code/join", headers=fh, json={"code": code})).status_code == 200

    # A new code replaces the old one; turning it off stops it.
    new_code = (await client.post(f"{API}/leagues/{lid}/invite-code", headers=h)).json()["invite_code"]
    assert new_code != code
    other = await register(client)
    resp = await client.post(f"{API}/league-invites/code/join", headers=other["headers"], json={"code": code})
    assert resp.status_code == 404
    await client.delete(f"{API}/leagues/{lid}/invite-code", headers=h)
    resp = await client.post(f"{API}/league-invites/code/join", headers=other["headers"], json={"code": new_code})
    assert resp.status_code == 404

    # The member leaves whenever they like; the organizer can't "leave" their own league.
    assert (await client.delete(f"{API}/leagues/{lid}/membership", headers=fh)).status_code == 204
    assert (await client.get(f"{API}/leagues/{lid}", headers=fh)).status_code == 404
    assert (await client.delete(f"{API}/leagues/{lid}/membership", headers=fh)).status_code == 404
    assert (await client.delete(f"{API}/leagues/{lid}/membership", headers=h)).status_code == 404


async def test_turning_private_drops_outside_followers(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    fan = await register(client)
    member = await register(client)
    league = await make_league(client, h, teams=2)
    lid = league["id"]
    team = league["team_list"][0]["id"]
    for person in (fan, member):
        await client.put(f"{API}/leagues/{lid}/follow", headers=person["headers"])
        await client.put(f"{API}/league-teams/{team}/follow", headers=person["headers"])
    await client.patch(f"{API}/leagues/{lid}", headers=h, json={"is_public": False})
    code = (await client.post(f"{API}/leagues/{lid}/invite-code", headers=h)).json()["invite_code"]
    await client.post(f"{API}/league-invites/code/join", headers=member["headers"], json={"code": code})
    await client.put(f"{API}/league-teams/{team}/follow", headers=member["headers"])

    assert (await client.get(f"{API}/leagues/{lid}", headers=fan["headers"])).status_code == 404
    async with SessionFactory() as session:
        from app.modules.leagues.models import LeagueFollow, TeamFollow

        league_followers = (
            await session.scalars(select(LeagueFollow.user_id).where(LeagueFollow.league_id == lid))
        ).all()
        team_followers = (await session.scalars(select(TeamFollow.user_id).where(TeamFollow.team_id == team))).all()
    assert {str(u) for u in league_followers} == {member["user"]["id"]}
    assert {str(u) for u in team_followers} == {member["user"]["id"]}
