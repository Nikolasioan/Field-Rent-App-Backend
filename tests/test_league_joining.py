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
    assert [(m["user_id"], m["role"]) for m in members["members"]] == [
        (org["user"]["id"], "main"),
        (friend["user"]["id"], "member"),
    ]
    assert [i["email"] for i in members["invites"]] == ["nobody@example.com"]
    assert (await client.get(f"{API}/leagues/{lid}/members", headers=fh)).status_code == 404

    # Members read but never write.
    assert (await client.patch(f"{API}/leagues/{lid}", headers=fh, json={"name": "Mine"})).status_code == 404
    team = league["team_list"][0]["id"]
    assert (await client.post(f"{API}/league-teams/{team}/players", headers=fh, json={"name": "X"})).status_code == 404
    await client.put(f"{API}/league-teams/{team}/follow", headers=fh)

    # The organizer removes them: access and notifications stop at once.
    assert (await client.delete(f"{API}/leagues/{lid}/members/{org['user']['id']}", headers=fh)).status_code == 404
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
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "invalid_invite_code"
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

    # The member leaves whenever they like; the only main coordinator can't leave.
    assert (await client.delete(f"{API}/leagues/{lid}/membership", headers=fh)).status_code == 204
    assert (await client.get(f"{API}/leagues/{lid}", headers=fh)).status_code == 404
    assert (await client.delete(f"{API}/leagues/{lid}/membership", headers=fh)).status_code == 404
    resp = await client.delete(f"{API}/leagues/{lid}/membership", headers=h)
    assert resp.json()["error"]["code"] == "last_main_coordinator"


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


async def accept_role(client: AsyncClient, person: dict[str, Any]) -> None:
    invitations = (await client.get(f"{API}/league-invites", headers=person["headers"])).json()
    assert invitations, "no invitation"
    resp = await client.post(f"{API}/league-invites/{invitations[0]['id']}/accept", headers=person["headers"])
    assert resp.status_code == 200, resp.text


async def test_coordinator_roles(client: AsyncClient) -> None:
    main = await register(client)
    h = main["headers"]
    coach = await register(client)
    ch = coach["headers"]
    second = await register(client)
    sh = second["headers"]
    member = await register(client)
    league = await make_league(client, h, teams=2, is_public=False)
    lid = league["id"]
    team = league["team_list"][0]["id"]

    # The creator is the main coordinator.
    detail = (await client.get(f"{API}/leagues/{lid}", headers=h)).json()
    assert detail["my_role"] == "main" and detail["is_organizer"] is True

    # Raising a role is an invitation the person accepts.
    resp = await client.post(
        f"{API}/leagues/{lid}/invites", headers=h, json={"email": coach["email"], "role": "coordinator"}
    )
    assert resp.status_code == 201 and resp.json()["role"] == "coordinator"
    assert (await client.get(f"{API}/leagues/{lid}", headers=ch)).status_code == 404  # not yet
    invitation = (await client.get(f"{API}/league-invites", headers=ch)).json()[0]
    assert invitation["role"] == "coordinator"
    await accept_role(client, coach)
    detail = (await client.get(f"{API}/leagues/{lid}", headers=ch)).json()
    assert detail["my_role"] == "coordinator" and detail["is_organizer"] is True

    # Coordinators run the competition…
    assert (await client.post(f"{API}/leagues/{lid}/teams", headers=ch, json={"name": "Coached"})).status_code == 201
    assert (await client.post(f"{API}/league-teams/{team}/players", headers=ch, json={"name": "P"})).status_code == 201
    assert (await client.post(f"{API}/leagues/{lid}/schedule", headers=ch, json={})).status_code == 200
    assert (await client.get(f"{API}/leagues/{lid}/members", headers=ch)).status_code == 200
    resp = await client.post(f"{API}/leagues/{lid}/invites", headers=ch, json={"email": member["email"]})
    assert resp.status_code == 201
    await accept_role(client, member)
    # …but don't change the league, delete it, or manage coordinators.
    for method, path, body in [
        ("PATCH", f"/leagues/{lid}", {"name": "Mine now"}),
        ("DELETE", f"/leagues/{lid}", None),
        ("POST", f"/leagues/{lid}/invites", {"email": second["email"], "role": "coordinator"}),
        ("PATCH", f"/leagues/{lid}/members/{main['user']['id']}", {"role": "member"}),
        ("DELETE", f"/leagues/{lid}/members/{main['user']['id']}", None),
    ]:
        resp = await client.request(method, f"{API}{path}", headers=ch, json=body)
        assert resp.status_code == 403, (method, path, resp.text)
    # Members don't run anything.
    mh = member["headers"]
    assert (await client.post(f"{API}/leagues/{lid}/teams", headers=mh, json={"name": "X"})).status_code == 404
    assert (await client.get(f"{API}/leagues/{lid}/members", headers=mh)).status_code == 404
    # A coordinator may take out members, not other coordinators.
    resp = await client.post(
        f"{API}/leagues/{lid}/invites", headers=h, json={"email": second["email"], "role": "coordinator"}
    )
    await accept_role(client, second)
    assert (await client.delete(f"{API}/leagues/{lid}/members/{second['user']['id']}", headers=ch)).status_code == 403
    assert (await client.delete(f"{API}/leagues/{lid}/members/{member['user']['id']}", headers=ch)).status_code == 204

    # Coordinators step down whenever they like; they stay members.
    resp = await client.patch(
        f"{API}/leagues/{lid}/members/{second['user']['id']}", headers=sh, json={"role": "member"}
    )
    assert resp.status_code == 204
    assert (await client.get(f"{API}/leagues/{lid}", headers=sh)).json()["my_role"] == "member"
    # Raising a role is never a direct change.
    resp = await client.patch(f"{API}/leagues/{lid}/members/{second['user']['id']}", headers=h, json={"role": "main"})
    assert resp.json()["error"]["code"] == "not_a_step_down"
    # The main coordinator takes a coordinator's role away at any time.
    assert (
        await client.patch(f"{API}/leagues/{lid}/members/{coach['user']['id']}", headers=h, json={"role": "member"})
    ).status_code == 204
    assert (await client.post(f"{API}/leagues/{lid}/teams", headers=ch, json={"name": "Nope"})).status_code == 404

    # The only main coordinator can't step down or leave…
    resp = await client.patch(f"{API}/leagues/{lid}/members/{main['user']['id']}", headers=h, json={"role": "member"})
    assert resp.json()["error"]["code"] == "last_main_coordinator"
    # …until someone else is main coordinator (invited by member id).
    resp = await client.post(
        f"{API}/leagues/{lid}/invites", headers=h, json={"user_id": second["user"]["id"], "role": "main"}
    )
    assert resp.status_code == 201, resp.text
    # Someone already in the league shows by name, never by email.
    assert resp.json()["email"] is None and resp.json()["user_id"] == second["user"]["id"]
    sent = (await client.get(f"{API}/leagues/{lid}/members", headers=h)).json()["invites"]
    assert [(i["email"], i["name"], i["role"]) for i in sent] == [(None, second["user"]["full_name"], "main")]
    await accept_role(client, second)
    assert (await client.get(f"{API}/leagues/{lid}", headers=sh)).json()["my_role"] == "main"
    assert "Test User" in (await client.get(f"{API}/leagues/{lid}", headers=sh)).json()["organizer_name"]
    # Main coordinators can't touch each other; each steps down only themselves.
    resp = await client.patch(f"{API}/leagues/{lid}/members/{main['user']['id']}", headers=sh, json={"role": "member"})
    assert resp.json()["error"]["code"] == "cannot_change_main"
    assert (await client.delete(f"{API}/leagues/{lid}/members/{main['user']['id']}", headers=sh)).status_code == 403
    resp = await client.patch(
        f"{API}/leagues/{lid}/members/{main['user']['id']}", headers=h, json={"role": "coordinator"}
    )
    assert resp.status_code == 204
    assert (await client.patch(f"{API}/leagues/{lid}", headers=sh, json={"name": "Renamed"})).status_code == 200
    assert (await client.patch(f"{API}/leagues/{lid}", headers=h, json={"name": "Again"})).status_code == 403

    # Inviting members by id only works for people already in the league.
    stranger = await register(client)
    resp = await client.post(
        f"{API}/leagues/{lid}/invites", headers=sh, json={"user_id": stranger["user"]["id"], "role": "coordinator"}
    )
    assert resp.status_code == 404
    bad = {"email": stranger["email"], "user_id": stranger["user"]["id"]}
    assert (await client.post(f"{API}/leagues/{lid}/invites", headers=sh, json=bad)).status_code == 422

    # Coordinators of public leagues are invited the same way; plain member invitations stay private-only.
    public = await make_league(client, h, teams=0)
    resp = await client.post(
        f"{API}/leagues/{public['id']}/invites", headers=h, json={"email": coach["email"], "role": "coordinator"}
    )
    assert resp.status_code == 201


async def test_account_deletion_and_coordinators(client: AsyncClient) -> None:
    main = await register(client)
    h = main["headers"]
    other = await register(client)
    coach = await register(client)
    league = await make_league(client, h, teams=2, is_public=False)
    lid = league["id"]

    # The only main coordinator can't delete their account: the answer lists the leagues to hand over.
    resp = await client.post(f"{API}/me/delete", headers=h, json={"password": "Secret123"})
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "sole_main_coordinator"
    assert resp.json()["error"]["details"] == [{"league_id": lid, "name": "Sunday League"}]

    # With another main coordinator, they can: the league stays and the other one is told.
    await client.post(f"{API}/leagues/{lid}/invites", headers=h, json={"email": other["email"], "role": "main"})
    await accept_role(client, other)
    await client.post(f"{API}/leagues/{lid}/invites", headers=h, json={"email": coach["email"], "role": "coordinator"})
    await accept_role(client, coach)
    resp = await client.post(f"{API}/me/delete", headers=h, json={"password": "Secret123"})
    assert resp.status_code == 204, resp.text
    detail = (await client.get(f"{API}/leagues/{lid}", headers=other["headers"])).json()
    assert detail["my_role"] == "main"
    members = (await client.get(f"{API}/leagues/{lid}/members", headers=other["headers"])).json()
    assert main["user"]["id"] not in [m["user_id"] for m in members["members"]]
    left = await notifications_of(other["user"]["id"], "league_coordinator_left")
    assert left and left[0].data["league"] == "Sunday League"


async def test_league_without_main_offers_longest_serving_coordinator(client: AsyncClient) -> None:
    from app.modules.leagues.membership import release_user
    from app.modules.users.models import User

    main = await register(client)
    h = main["headers"]
    first = await register(client)
    later = await register(client)
    league = await make_league(client, h, teams=0, is_public=False)
    lid = league["id"]
    for person in (first, later):
        await client.post(
            f"{API}/leagues/{lid}/invites", headers=h, json={"email": person["email"], "role": "coordinator"}
        )
        await accept_role(client, person)

    # An account removed without the usual checks (for example by an administrator).
    async with SessionFactory() as session:
        user = await session.get(User, main["user"]["id"])
        assert user is not None
        await release_user(session, user)
        await session.commit()

    offers = (await client.get(f"{API}/league-invites", headers=first["headers"])).json()
    assert [(o["league_id"], o["role"]) for o in offers] == [(lid, "main")]
    assert (await client.get(f"{API}/league-invites", headers=later["headers"])).json() == []
    await accept_role(client, first)
    assert (await client.get(f"{API}/leagues/{lid}", headers=first["headers"])).json()["my_role"] == "main"


async def test_role_and_removal_notifications(client: AsyncClient) -> None:
    main = await register(client)
    h = main["headers"]
    other_main = await register(client)
    coach = await register(client)
    member = await register(client)
    league = await make_league(client, h, teams=2, is_public=False)
    lid = league["id"]
    for person, role in ((other_main, "main"), (coach, "coordinator"), (member, "member")):
        await client.post(f"{API}/leagues/{lid}/invites", headers=h, json={"email": person["email"], "role": role})
        await accept_role(client, person)

    # New coordinators reach the main coordinators as one grouped notice; a new member stays quiet.
    grouped = await notifications_of(main["user"]["id"], "league_coordinators")
    assert len(grouped) == 1
    assert [(i["name"], i["change"], i["role"]) for i in grouped[0].data["items"]] == [
        (other_main["user"]["full_name"], "joined", "main"),
        (coach["user"]["full_name"], "joined", "coordinator"),
    ]
    assert not await notifications_of(coach["user"]["id"], "league_coordinators")  # not a main coordinator

    # A coordinator stepping down joins the same notice, replacing their earlier line.
    resp = await client.patch(
        f"{API}/leagues/{lid}/members/{coach['user']['id']}", headers=coach["headers"], json={"role": "member"}
    )
    assert resp.status_code == 204
    items = (await notifications_of(main["user"]["id"], "league_coordinators"))[0].data["items"]
    assert (coach["user"]["full_name"], "stepped_down", "member") in [
        (i["name"], i["change"], i["role"]) for i in items
    ]
    assert len(items) == 2

    # Losing a coordinator role, or being taken out, tells the person.
    await client.post(
        f"{API}/leagues/{lid}/invites", headers=h, json={"user_id": coach["user"]["id"], "role": "coordinator"}
    )
    await accept_role(client, coach)
    await client.patch(f"{API}/leagues/{lid}/members/{coach['user']['id']}", headers=h, json={"role": "member"})
    removed_role = await notifications_of(coach["user"]["id"], "league_role_removed")
    assert removed_role and removed_role[0].data["by"] == main["user"]["full_name"]
    await client.delete(f"{API}/leagues/{lid}/members/{member['user']['id']}", headers=h)
    removed = await notifications_of(member["user"]["id"], "league_removed")
    assert removed and removed[0].data == {"league_id": lid, "league": "Sunday League", "public": False}

    # Members leaving or declining stay quiet; nobody is told when the coach (now a member) leaves.
    before = len((await notifications_of(main["user"]["id"], "league_coordinators"))[0].data["items"])
    await client.delete(f"{API}/leagues/{lid}/membership", headers=coach["headers"])
    after = (await notifications_of(main["user"]["id"], "league_coordinators"))[0].data["items"]
    assert len(after) == before and after[-1]["change"] != "left"


async def test_removal_notice_dropped_when_back_in_league(client: AsyncClient) -> None:
    from app.modules.notifications import freshness

    main = await register(client)
    h = main["headers"]
    member = await register(client)
    league = await make_league(client, h, teams=2, is_public=False)
    lid = league["id"]
    await client.post(f"{API}/leagues/{lid}/invites", headers=h, json={"email": member["email"]})
    await accept_role(client, member)
    await client.delete(f"{API}/leagues/{lid}/members/{member['user']['id']}", headers=h)
    await client.post(f"{API}/leagues/{lid}/invites", headers=h, json={"email": member["email"]})
    await accept_role(client, member)
    notice = (await notifications_of(member["user"]["id"], "league_removed"))[0]
    async with SessionFactory() as session:
        assert await freshness.refresh(session, notice) is None


async def test_request_of_a_deleted_account_can_not_be_approved(client: AsyncClient) -> None:
    org = await register(client)
    fan = await register(client)
    league = await make_league(client, org["headers"], teams=2)
    lid = league["id"]
    await client.patch(f"{API}/leagues/{lid}", headers=org["headers"], json={"accepts_requests": True})
    resp = await client.post(f"{API}/leagues/{lid}/join-requests", headers=fan["headers"], json=request_body())
    request_id = resp.json()["id"]

    # Deleting the account withdraws the request; answering it afterwards finds nothing.
    assert (
        await client.post(f"{API}/me/delete", headers=fan["headers"], json={"password": "Secret123"})
    ).status_code == 204
    resp = await client.post(f"{API}/league-join-requests/{request_id}/approve", headers=org["headers"])
    assert resp.status_code == 404
    teams = (await client.get(f"{API}/leagues/{lid}", headers=org["headers"])).json()["teams"]
    assert len(teams) == 2
