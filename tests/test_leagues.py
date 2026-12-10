"""Leagues API: organizing, fixtures, sport-correct results, tables, statistics and access control."""

from typing import Any

from httpx import AsyncClient

from tests.conftest import API, register, setup_venue


async def make_league(
    client: AsyncClient,
    h: dict[str, str],
    *,
    sport: str = "football",
    fmt: str = "round_robin",
    teams: int = 4,
    **extra: Any,
) -> dict[str, Any]:
    resp = await client.post(
        f"{API}/leagues", headers=h, json={"name": "Sunday League", "sport": sport, "format": fmt, **extra}
    )
    assert resp.status_code == 201, resp.text
    league = resp.json()
    league["team_list"] = []
    for i in range(teams):
        resp = await client.post(f"{API}/leagues/{league['id']}/teams", headers=h, json={"name": f"Team {i + 1}"})
        assert resp.status_code == 201, resp.text
        league["team_list"].append(resp.json())
    return league


async def add_player(client: AsyncClient, h: dict[str, str], team_id: str, name: str, number: int) -> str:
    resp = await client.post(f"{API}/league-teams/{team_id}/players", headers=h, json={"name": name, "number": number})
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def schedule(client: AsyncClient, h: dict[str, str], league_id: str, **body: Any) -> list[dict[str, Any]]:
    resp = await client.post(f"{API}/leagues/{league_id}/schedule", headers=h, json=body)
    assert resp.status_code == 200, resp.text
    return list(resp.json())


def find_match(matches: list[dict[str, Any]], home: str, away: str) -> dict[str, Any]:
    return next(m for m in matches if m["home_team"] and {m["home_team"]["id"], m["away_team"]["id"]} == {home, away})


def score_for(match: dict[str, Any], home_id: str, home: int, away: int) -> dict[str, int]:
    """Score body from the point of view of `home_id`, whichever side it plays on."""
    if match["home_team"]["id"] == home_id:
        return {"home_score": home, "away_score": away}
    return {"home_score": away, "away_score": home}


async def test_round_robin_flow_and_table(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    league = await make_league(client, h, settings={"legs": 2})
    assert league["status"] == "draft" and league["settings"]["points_win"] == 3
    t1, t2, t3, _ = (t["id"] for t in league["team_list"])

    matches = await schedule(
        client, h, league["id"], start_date="2027-01-10", days_between_rounds=7, kickoff_time="19:30"
    )
    assert len(matches) == 12
    assert matches[0]["scheduled_at"].startswith("2027-01-10T19:30:00+02:00")

    # 1 beats 2, 1 draws 3
    m = find_match(matches, t1, t2)
    resp = await client.put(f"{API}/league-matches/{m['id']}/result", headers=h, json=score_for(m, t1, 2, 0))
    assert resp.status_code == 200, resp.text
    m = find_match(matches, t1, t3)
    resp = await client.put(f"{API}/league-matches/{m['id']}/result", headers=h, json=score_for(m, t1, 1, 1))
    assert resp.status_code == 200, resp.text

    resp = await client.get(f"{API}/leagues/{league['id']}/standings")
    rows = resp.json()["groups"][0]["rows"]
    top = rows[0]
    assert top["team"]["id"] == t1
    assert (top["played"], top["won"], top["drawn"], top["points"], top["diff"]) == (2, 1, 1, 4, 2)
    assert sorted(top["form"]) == ["D", "W"]  # in fixture order
    assert rows[-1]["team"]["id"] == t2 and rows[-1]["points"] == 0

    detail = (await client.get(f"{API}/leagues/{league['id']}")).json()
    assert detail["status"] == "active" and detail["has_results"] is True

    # Teams and the fixture format are frozen now.
    resp = await client.post(f"{API}/leagues/{league['id']}/teams", headers=h, json={"name": "Late"})
    assert resp.status_code == 409
    resp = await client.patch(f"{API}/leagues/{league['id']}", headers=h, json={"settings": {"legs": 1}})
    assert resp.status_code == 409
    # Points can still change, and the table follows.
    resp = await client.patch(f"{API}/leagues/{league['id']}", headers=h, json={"settings": {"points_win": 2}})
    assert resp.status_code == 200
    rows = (await client.get(f"{API}/leagues/{league['id']}/standings")).json()["groups"][0]["rows"]
    assert rows[0]["points"] == 3

    # Results exist: the schedule cannot be regenerated.
    resp = await client.post(f"{API}/leagues/{league['id']}/schedule", headers=h, json={})
    assert resp.status_code == 409


async def test_football_events_stats_and_suspensions(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    league = await make_league(client, h, teams=3, settings={"yellow_cards_for_suspension": 2, "legs": 2})
    t1, t2, t3 = (t["id"] for t in league["team_list"])
    striker = await add_player(client, h, t1, "Striker", 9)
    winger = await add_player(client, h, t1, "Winger", 7)
    defender = await add_player(client, h, t2, "Defender", 4)
    matches = await schedule(client, h, league["id"])
    m12 = min(
        (m for m in matches if {m["home_team"]["id"], m["away_team"]["id"]} == {t1, t2}), key=lambda m: m["round"]
    )
    t1_side = "home" if m12["home_team"]["id"] == t1 else "away"

    def body(**events: Any) -> dict[str, Any]:
        return {**score_for(m12, t1, 2, 1), **events}

    goal = {"type": "goal", "team_id": t1, "player_id": striker, "assist_player_id": winger, "minute": 10}
    bad_bodies = [
        # assist by an opponent
        body(events=[{**goal, "assist_player_id": defender}]),
        # player not in the team the event says
        body(events=[{**goal, "player_id": defender}]),
        # more goals for team 1 than its score
        body(events=[goal, goal, {**goal, "minute": 80}]),
        # assist on a penalty
        body(events=[{**goal, "type": "penalty_goal"}]),
        # two yellows plus a red
        body(
            events=[
                {"type": "yellow_card", "team_id": t2, "player_id": defender},
                {"type": "yellow_card", "team_id": t2, "player_id": defender},
                {"type": "red_card", "team_id": t2, "player_id": defender},
            ]
        ),
        # unknown field (mass assignment)
        body(events=[], winner_team_id=t1),
        # sets are not part of football
        body(sets=[{"home": 6, "away": 0}]),
    ]
    for bad in bad_bodies:
        resp = await client.put(f"{API}/league-matches/{m12['id']}/result", headers=h, json=bad)
        assert resp.status_code == 422, (bad, resp.text)

    events = [
        goal,
        {"type": "own_goal", "team_id": t2, "player_id": defender, "minute": 30},
        {"type": "yellow_card", "team_id": t2, "player_id": defender, "minute": 40},
        {"type": "yellow_card", "team_id": t2, "player_id": defender, "minute": 70},
    ]
    resp = await client.put(f"{API}/league-matches/{m12['id']}/result", headers=h, json=body(events=events))
    assert resp.status_code == 200, resp.text
    assert resp.json()["winner_team_id"] == t1 and t1_side in ("home", "away")

    stats = (await client.get(f"{API}/leagues/{league['id']}/stats")).json()
    cats = {c["key"]: c["entries"] for c in stats["categories"]}
    assert cats["goals"][0]["player_id"] == striker and cats["goals"][0]["value"] == 1
    assert cats["assists"][0]["player_id"] == winger
    assert cats["red_cards"][0]["player_id"] == defender  # sent off with a second yellow
    # Sent off: misses team 2's next match.
    assert [s["player_id"] for s in stats["suspended"]] == [defender]

    # Team 2's next match after the red card.
    m23 = min(
        (m for m in matches if t2 in (m["home_team"]["id"], m["away_team"]["id"]) and m["round"] > m12["round"]),
        key=lambda m: m["round"],
    )
    detail = (await client.get(f"{API}/league-matches/{m23['id']}")).json()
    side = "home_players" if detail["home_team"]["id"] == t2 else "away_players"
    assert detail[side][0]["suspended"] is True

    # Team 2 plays its next match: the ban is served.
    resp = await client.put(
        f"{API}/league-matches/{m23['id']}/result", headers=h, json={"home_score": 0, "away_score": 0}
    )
    assert resp.status_code == 200
    stats = (await client.get(f"{API}/leagues/{league['id']}/stats")).json()
    assert stats["suspended"] == []

    team = (await client.get(f"{API}/league-teams/{t2}")).json()
    assert team["players"][0]["red_cards"] == 1 and team["players"][0]["yellow_cards"] == 2
    assert team["form"] == ["L", "D"]
    assert t3

    # Players with match records cannot be deleted (their numbers would vanish from the stats).
    resp = await client.delete(f"{API}/league-players/{striker}", headers=h)
    assert resp.status_code == 409


async def test_knockout_bracket_propagation(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    league = await make_league(client, h, fmt="knockout", teams=6)
    seeds = [t["id"] for t in league["team_list"]]
    matches = await schedule(client, h, league["id"])
    assert len(matches) == 5
    first = [m for m in matches if m["round"] == 1]
    assert len(first) == 2
    second = [m for m in matches if m["round"] == 2]
    assert {m["home_team"]["id"] for m in second} == {seeds[0], seeds[1]}

    # Seed 4 vs 5: draw needs penalties.
    m = next(m for m in first if m["home_team"]["id"] == seeds[3])
    resp = await client.put(
        f"{API}/league-matches/{m['id']}/result", headers=h, json={"home_score": 1, "away_score": 1}
    )
    assert resp.status_code == 422
    resp = await client.put(
        f"{API}/league-matches/{m['id']}/result",
        headers=h,
        json={"home_score": 1, "away_score": 1, "penalties": {"home": 2, "away": 4}},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["winner_team_id"] == seeds[4]

    nxt = (await client.get(f"{API}/league-matches/{m['next_match_id']}")).json()
    assert nxt["away_team"]["id"] == seeds[4]

    # Cancelling a knockout match is refused (it needs a winner).
    resp = await client.patch(f"{API}/league-matches/{nxt['id']}", headers=h, json={"status": "cancelled"})
    assert resp.status_code == 409
    # Walkover in the next round; the earlier result is now locked.
    resp = await client.post(f"{API}/league-matches/{nxt['id']}/walkover", headers=h, json={"winner": "home"})
    assert resp.status_code == 200 and resp.json()["home_score"] == 3
    resp = await client.delete(f"{API}/league-matches/{m['id']}/result", headers=h)
    assert resp.status_code == 409
    # Undo the walkover, then the first result can be removed and the slot empties again.
    assert (await client.delete(f"{API}/league-matches/{nxt['id']}/result", headers=h)).status_code == 200
    assert (await client.delete(f"{API}/league-matches/{m['id']}/result", headers=h)).status_code == 200
    nxt = (await client.get(f"{API}/league-matches/{nxt['id']}")).json()
    assert nxt["away_team"] is None
    resp = await client.put(
        f"{API}/league-matches/{nxt['id']}/result", headers=h, json={"home_score": 1, "away_score": 0}
    )
    assert resp.status_code == 409  # opponent unknown

    standings = (await client.get(f"{API}/leagues/{league['id']}/standings")).json()
    assert standings["groups"] == []


async def test_basketball_box_score(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    league = await make_league(client, h, sport="basketball", teams=2)
    t1, t2 = (t["id"] for t in league["team_list"])
    p1 = await add_player(client, h, t1, "Guard", 1)
    (m,) = await schedule(client, h, league["id"])
    home_id = m["home_team"]["id"]
    periods = [{"home": 20, "away": 20}] * 4 + [{"home": 12, "away": 9}]
    lines = [{"player_id": p1, "stats": {"points": 30, "rebounds": 8, "assists": 5, "fouls": 6}}]
    resp = await client.put(
        f"{API}/league-matches/{m['id']}/result", headers=h, json={"periods": periods, "player_stats": lines}
    )
    assert resp.status_code == 422  # 6 fouls with a FIBA limit of 5
    lines[0]["stats"]["fouls"] = 3
    lines[0]["stats"]["dunks"] = 3
    resp = await client.put(
        f"{API}/league-matches/{m['id']}/result", headers=h, json={"periods": periods, "player_stats": lines}
    )
    assert resp.status_code == 422  # unknown statistic
    del lines[0]["stats"]["dunks"]
    resp = await client.put(
        f"{API}/league-matches/{m['id']}/result", headers=h, json={"periods": periods, "player_stats": lines}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["home_score"] == 92 and resp.json()["winner_team_id"] == home_id

    rows = (await client.get(f"{API}/leagues/{league['id']}/standings")).json()["groups"][0]["rows"]
    assert [r["points"] for r in rows] == [2, 1]  # FIBA: 2 for a win, 1 for a loss
    stats = (await client.get(f"{API}/leagues/{league['id']}/stats")).json()
    points = next(c for c in stats["categories"] if c["key"] == "points")["entries"][0]
    assert points["value"] == 30 and points["per_game"] == 30.0
    assert t2


async def test_volleyball_and_padel_tables(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    league = await make_league(client, h, sport="volleyball", teams=2)
    (m,) = await schedule(client, h, league["id"])
    five = [(25, 20), (20, 25), (25, 22), (23, 25), (15, 12)]
    resp = await client.put(
        f"{API}/league-matches/{m['id']}/result",
        headers=h,
        json={"sets": [{"home": a, "away": b} for a, b in five]},
    )
    assert resp.status_code == 200, resp.text
    rows = (await client.get(f"{API}/leagues/{league['id']}/standings")).json()["groups"][0]["rows"]
    assert [(r["points"], r["sets_won"], r["sets_lost"]) for r in rows] == [(2, 3, 2), (1, 2, 3)]
    assert rows[0]["rallies_won"] == 108

    league = await make_league(client, h, sport="padel", teams=2, settings={"final_set": "super_tiebreak"})
    (m,) = await schedule(client, h, league["id"])
    resp = await client.put(
        f"{API}/league-matches/{m['id']}/result",
        headers=h,
        json={"sets": [{"home": 6, "away": 4}, {"home": 3, "away": 6}, {"home": 10, "away": 7}]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["detail"]["super_tiebreak"] is True
    rows = (await client.get(f"{API}/leagues/{league['id']}/standings")).json()["groups"][0]["rows"]
    assert (rows[0]["games_won"], rows[0]["games_lost"]) == (10, 10)  # super tie-break counts as one game

    # Scoring rules are locked once a result exists.
    resp = await client.patch(f"{API}/leagues/{league['id']}", headers=h, json={"settings": {"sets_to_win": 3}})
    assert resp.status_code == 409


async def test_groups_then_knockout(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    league = await make_league(
        client, h, fmt="groups_knockout", teams=8, settings={"groups": 2, "advance_per_group": 2}
    )
    matches = await schedule(client, h, league["id"])
    assert len(matches) == 12 and {m["group_label"] for m in matches} == {"A", "B"}
    resp = await client.post(f"{API}/leagues/{league['id']}/knockout", headers=h, json={})
    assert resp.status_code == 409  # groups not finished
    for m in matches:
        resp = await client.post(f"{API}/league-matches/{m['id']}/walkover", headers=h, json={"winner": "home"})
        assert resp.status_code == 200
    detail = (await client.get(f"{API}/leagues/{league['id']}")).json()
    assert detail["can_start_knockout"] is True and detail["status"] == "active"
    standings = (await client.get(f"{API}/leagues/{league['id']}/standings")).json()
    assert [g["label"] for g in standings["groups"]] == ["A", "B"]
    assert [r["qualifies"] for r in standings["groups"][0]["rows"]] == [True, True, False, False]

    resp = await client.post(f"{API}/leagues/{league['id']}/knockout", headers=h, json={"start_date": "2027-03-01"})
    assert resp.status_code == 200, resp.text
    bracket = [m for m in resp.json() if m["stage"] == "knockout"]
    assert len(bracket) == 3
    groups = {t["id"]: t["group_label"] for t in detail["teams"]}
    for semi in (m for m in bracket if m["round"] == 1):
        assert groups[semi["home_team"]["id"]] != groups[semi["away_team"]["id"]]
    resp = await client.post(f"{API}/leagues/{league['id']}/knockout", headers=h, json={})
    assert resp.status_code == 409


async def test_custom_league_and_access_control(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    other = await register(client)
    oh = other["headers"]
    league = await make_league(client, h, fmt="custom", teams=2, is_public=False)
    t1, t2 = (t["id"] for t in league["team_list"])
    foreign = await make_league(client, oh, fmt="custom", teams=1)

    resp = await client.post(f"{API}/leagues/{league['id']}/schedule", headers=h, json={})
    assert resp.status_code == 409
    resp = await client.post(
        f"{API}/leagues/{league['id']}/matches",
        headers=h,
        json={"home_team_id": t1, "away_team_id": foreign["team_list"][0]["id"]},
    )
    assert resp.status_code == 404  # team of another league
    resp = await client.post(
        f"{API}/leagues/{league['id']}/matches",
        headers=h,
        json={"home_team_id": t1, "away_team_id": t2, "knockout": True},
    )
    assert resp.status_code == 201
    match = resp.json()

    # Somebody else: a private league doesn't exist for them, not even by direct API calls.
    reads = [
        f"/leagues/{league['id']}",
        f"/leagues/{league['id']}/standings",
        f"/leagues/{league['id']}/stats",
        f"/leagues/{league['id']}/matches",
        f"/league-teams/{t1}",
        f"/league-matches/{match['id']}",
    ]
    for path in reads:
        assert (await client.get(f"{API}{path}", headers=oh)).status_code == 404, path
        assert (await client.get(f"{API}{path}")).status_code == 404, path
    assert (await client.put(f"{API}/leagues/{league['id']}/follow", headers=oh)).status_code == 404
    assert (await client.put(f"{API}/league-teams/{t1}/follow", headers=oh)).status_code == 404
    writes = [
        ("PATCH", f"/leagues/{league['id']}", {"name": "Hijacked"}),
        ("DELETE", f"/leagues/{league['id']}", None),
        ("POST", f"/leagues/{league['id']}/teams", {"name": "Intruders"}),
        ("PATCH", f"/league-teams/{t1}", {"name": "Hijacked"}),
        ("POST", f"/league-teams/{t1}/players", {"name": "Spy"}),
        ("PUT", f"/league-matches/{match['id']}/result", {"home_score": 9, "away_score": 0}),
        ("POST", f"/league-matches/{match['id']}/walkover", {"winner": "away"}),
        ("DELETE", f"/league-matches/{match['id']}", None),
    ]
    for method, path, body in writes:
        resp = await client.request(method, f"{API}{path}", headers=oh, json=body)
        assert resp.status_code == 404, (method, path, resp.text)
        resp = await client.request(method, f"{API}{path}", json=body)
        assert resp.status_code == 401, (method, path)

    # Unlisted leagues stay out of the public list; the organizer sees them under "mine".
    public = (await client.get(f"{API}/leagues")).json()
    assert league["id"] not in [i["id"] for i in public["items"]]
    mine = (await client.get(f"{API}/leagues", params={"mine": True}, headers=h)).json()
    assert league["id"] in [i["id"] for i in mine["items"]]

    # Captain phone numbers are only shown to the organizer.
    await client.patch(f"{API}/leagues/{league['id']}", headers=h, json={"is_public": True})
    assert (await client.get(f"{API}/leagues/{league['id']}", headers=oh)).json()["is_organizer"] is False
    await client.patch(f"{API}/league-teams/{t1}", headers=h, json={"contact_phone": "+30 690 000 0000"})
    public_team = (await client.get(f"{API}/league-teams/{t1}")).json()
    assert public_team["contact_phone"] is None
    own_team = (await client.get(f"{API}/league-teams/{t1}", headers=h)).json()
    assert own_team["contact_phone"] == "+30 690 000 0000"


async def test_venue_link_and_fields(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    h = venue["h"]
    stranger = await register(client)
    resp = await client.post(
        f"{API}/leagues",
        headers=stranger["headers"],
        json={"name": "Fake", "sport": "football", "format": "custom", "company_id": venue["company"]["id"]},
    )
    assert resp.status_code == 404  # not their venue

    league = await make_league(client, h, fmt="custom", teams=2, company_id=venue["company"]["id"])
    assert league["company"]["name"] == "Arena Sports"
    t1, t2 = (t["id"] for t in league["team_list"])
    resp = await client.post(
        f"{API}/leagues/{league['id']}/matches",
        headers=h,
        json={
            "home_team_id": t1,
            "away_team_id": t2,
            "field_id": venue["field"]["id"],
            "scheduled_at": "2027-02-01T20:00:00",
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["field_name"] == "Pitch 1"
    assert resp.json()["scheduled_at"].endswith("+02:00")  # interpreted in the league's time zone

    listed = (await client.get(f"{API}/leagues", params={"company_id": venue["company"]["id"]})).json()
    assert [i["id"] for i in listed["items"]] == [league["id"]]


async def test_league_input_validation(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    bad = [
        {"name": "X", "sport": "football", "format": "round_robin", "settings": {"points_win": 99}},
        {"name": "X", "sport": "volleyball", "format": "round_robin", "settings": {"best_of": 4}},
        {"name": "X", "sport": "football", "format": "round_robin", "timezone": "Mars/Olympus"},
        {"name": "X", "sport": "cricket", "format": "round_robin"},
        {"name": "X", "sport": "football", "format": "round_robin", "organizer_id": org["user"]["id"]},
    ]
    for body in bad:
        resp = await client.post(f"{API}/leagues", headers=h, json=body)
        assert resp.status_code == 422, body
    league = await make_league(client, h, teams=1)
    resp = await client.post(f"{API}/leagues/{league['id']}/teams", headers=h, json={"name": "team 1"})
    assert resp.status_code == 409  # names are unique, ignoring case
    resp = await client.post(f"{API}/leagues/{league['id']}/schedule", headers=h, json={})
    assert resp.status_code == 409  # needs two teams
    team = league["team_list"][0]["id"]
    await add_player(client, h, team, "A", 10)
    resp = await client.post(f"{API}/league-teams/{team}/players", headers=h, json={"name": "B", "number": 10})
    assert resp.status_code == 409  # shirt number taken
