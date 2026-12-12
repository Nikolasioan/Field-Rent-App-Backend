"""Closing a venue or field with bookings ahead, the organizer's team limit, the Following list,
account deletion dropping follows, and public share links for leagues."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.database import SessionFactory
from app.modules.leagues.models import LeagueFollow, TeamFollow
from app.modules.notifications.models import Notification
from tests.conftest import API, FakeGateway, local_dt, next_weekday_date, register, setup_venue
from tests.test_leagues import make_league
from tests.test_payments import _book_online, _online_venue, _webhook


async def _book_on_site(
    client: AsyncClient, venue: dict[str, Any], player: dict[str, Any], hour: int
) -> dict[str, Any]:
    payload = {
        "field_id": venue["field"]["id"],
        "start_at": local_dt(next_weekday_date(), hour).isoformat(),
        "payment_method": "on_site",
    }
    resp = await client.post(f"{API}/bookings", headers=player["headers"], json=payload)
    assert resp.status_code == 201, resp.text
    return dict(resp.json()["booking"])


async def _cancelled_notices(user_id: str) -> int:
    async with SessionFactory() as session:
        count = await session.scalar(
            select(func.count()).where(Notification.user_id == user_id, Notification.type == "booking_cancelled")
        )
        return int(count or 0)


async def test_closing_a_field_cancels_and_refunds_only_when_asked(client: AsyncClient, gateway: FakeGateway) -> None:
    venue = await _online_venue(client)
    paying, walk_in = await register(client), await register(client)
    online = (await _book_online(client, venue, paying, hour=18))["booking"]
    await _webhook(client, "evt_1", "payment_intent.succeeded", {"id": "pi_1", "amount_received": 4000})
    on_site = await _book_on_site(client, venue, walk_in, hour=20)
    url = f"{API}/owner/fields/{venue['field']['id']}"

    # Refused while bookings are ahead; nothing changes.
    resp = await client.patch(url, headers=venue["h"], json={"is_active": False})
    assert resp.status_code == 409, resp.text
    error = resp.json()["error"]
    assert error["code"] == "has_upcoming_bookings" and error["details"] == {"count": 2}
    assert (await client.get(f"{API}/bookings/{online['id']}", headers=paying["headers"])).json()[
        "status"
    ] == "confirmed"

    # A rejected change in the same request cancels nothing.
    resp = await client.patch(
        url, headers=venue["h"], json={"is_active": False, "cancel_upcoming_bookings": True, "name": None}
    )
    assert resp.status_code == 422
    assert gateway.refunds == []

    resp = await client.patch(
        url,
        headers=venue["h"],
        json={"is_active": False, "cancel_upcoming_bookings": True, "cancellation_reason": "Pitch renovation"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["is_active"] is False
    first = (await client.get(f"{API}/bookings/{online['id']}", headers=paying["headers"])).json()
    second = (await client.get(f"{API}/bookings/{on_site['id']}", headers=walk_in["headers"])).json()
    assert first["status"] == second["status"] == "cancelled"
    assert first["payment_status"] == "refunded" and gateway.refunds == [("pi_1", 4000)]
    assert first["cancellation_reason"] == "Pitch renovation"
    assert await _cancelled_notices(paying["user"]["id"]) == 1
    assert await _cancelled_notices(walk_in["user"]["id"]) == 1

    # Nothing is left: opening it again and closing it again need no confirmation.
    assert (await client.patch(url, headers=venue["h"], json={"is_active": True})).status_code == 200
    assert (await client.patch(url, headers=venue["h"], json={"is_active": False})).status_code == 200


async def test_closing_a_venue_cancels_its_bookings_and_stops_new_ones(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    booking = await _book_on_site(client, venue, player, hour=19)
    url = f"{API}/owner/companies/{venue['company']['id']}"

    resp = await client.patch(url, headers=venue["h"], json={"is_active": False})
    assert resp.json()["error"]["code"] == "has_upcoming_bookings"
    assert resp.json()["error"]["details"] == {"count": 1}

    resp = await client.patch(url, headers=venue["h"], json={"is_active": False, "cancel_upcoming_bookings": True})
    assert resp.status_code == 200, resp.text
    detail = (await client.get(f"{API}/bookings/{booking['id']}", headers=player["headers"])).json()
    assert detail["status"] == "cancelled" and detail["cancellation_reason"] == "The venue is closed on the app"

    # The closed venue takes no bookings.
    other = await register(client)
    payload = {
        "field_id": venue["field"]["id"],
        "start_at": local_dt(next_weekday_date(), 21).isoformat(),
        "payment_method": "on_site",
    }
    assert (await client.post(f"{API}/bookings", headers=other["headers"], json=payload)).status_code == 404

    # Someone else can't close a venue they don't own, flag or not.
    stranger = await setup_venue(client)
    resp = await client.patch(url, headers=stranger["h"], json={"is_active": True, "cancel_upcoming_bookings": True})
    assert resp.status_code == 404


async def test_team_limit(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    for bad in (1, 33):
        resp = await client.post(
            f"{API}/leagues", headers=h, json={"name": "Too", "sport": "football", "format": "custom", "max_teams": bad}
        )
        assert resp.status_code == 422
    league = await make_league(client, h, teams=3, max_teams=3)
    lid = league["id"]
    assert league["max_teams"] == 3

    resp = await client.post(f"{API}/leagues/{lid}/teams", headers=h, json={"name": "Fourth"})
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "team_limit"
    detail = (await client.get(f"{API}/leagues/{lid}", headers=h)).json()
    assert detail["join_closed"] == "full" and detail["max_teams"] == 3

    # Join requests stop too.
    await client.patch(f"{API}/leagues/{lid}", headers=h, json={"accepts_requests": True})
    fan = await register(client)
    resp = await client.post(
        f"{API}/leagues/{lid}/join-requests", headers=fan["headers"], json={"team_name": "Late", "players": []}
    )
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "team_limit"
    assert (await client.get(f"{API}/leagues/{lid}", headers=fan["headers"])).json()["can_request"] is False

    # Never below the teams already in.
    resp = await client.patch(f"{API}/leagues/{lid}", headers=h, json={"max_teams": 2})
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "below_team_count"

    resp = await client.patch(f"{API}/leagues/{lid}", headers=h, json={"max_teams": 4})
    assert resp.status_code == 200 and resp.json()["max_teams"] == 4 and resp.json()["join_closed"] is None
    assert (await client.post(f"{API}/leagues/{lid}/teams", headers=h, json={"name": "Fourth"})).status_code == 201

    # Removing the limit falls back to the app-wide one.
    resp = await client.patch(f"{API}/leagues/{lid}", headers=h, json={"max_teams": None})
    assert resp.json()["max_teams"] is None
    summary = (await client.get(f"{API}/leagues", params={"mine": True}, headers=h)).json()["items"][0]
    assert summary["max_teams"] is None and summary["team_count"] == 4


async def test_following_list_and_account_deletion_drops_follows(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    fan = await register(client)
    fh = fan["headers"]
    followed = await make_league(client, h, teams=2)
    by_team = await make_league(client, h, teams=2)
    await make_league(client, h, teams=2)  # not followed
    private = await make_league(client, h, teams=2, is_public=False)

    assert (await client.put(f"{API}/leagues/{followed['id']}/follow", headers=fh)).status_code == 204
    team_id = by_team["team_list"][0]["id"]
    assert (await client.put(f"{API}/league-teams/{team_id}/follow", headers=fh)).status_code == 204
    # A private league can't be followed from outside.
    assert (await client.put(f"{API}/leagues/{private['id']}/follow", headers=fh)).status_code == 404

    listed = (await client.get(f"{API}/leagues", params={"following": True}, headers=fh)).json()
    assert {i["id"] for i in listed["items"]} == {followed["id"], by_team["id"]} and listed["total"] == 2
    assert (await client.get(f"{API}/leagues", params={"following": True})).json()["items"] == []

    resp = await client.post(f"{API}/me/delete", headers=fh, json={"password": "Secret123"})
    assert resp.status_code == 204, resp.text
    async with SessionFactory() as session:
        leagues = await session.scalar(select(func.count()).where(LeagueFollow.user_id == fan["user"]["id"]))
        teams = await session.scalar(select(func.count()).where(TeamFollow.user_id == fan["user"]["id"]))
    assert leagues == 0 and teams == 0


async def test_share_links(client: AsyncClient) -> None:
    org = await register(client)
    h = org["headers"]
    public = await make_league(client, h, teams=2, name="<b>Sunday</b> Cup", season="2027")
    private = await make_league(client, h, teams=2, is_public=False)

    assert public["share_url"].endswith(f"/l/{public['id']}")
    assert private["share_url"] is None

    page = await client.get(f"/l/{public['id']}")
    assert page.status_code == 200
    assert "&lt;b&gt;Sunday&lt;/b&gt; Cup" in page.text and "<b>Sunday" not in page.text
    assert "Football · 2027 · 2 teams" in page.text
    assert f"intent://leagues/{public['id']}#Intent;scheme=sportspot;package=com.sportspot.app;" in page.text
    assert "script-src" not in page.headers["content-security-policy"]

    # A private league answers like a league that doesn't exist.
    hidden = await client.get(f"/l/{private['id']}")
    missing = await client.get("/l/00000000-0000-0000-0000-000000000000")
    assert hidden.status_code == missing.status_code == 404
    assert hidden.text == missing.text
    assert (await client.get("/l/not-an-id")).status_code == 422

    assert (await client.get("/.well-known/assetlinks.json")).json() == []
    assert (await client.get("/.well-known/apple-app-site-association")).json() == {"applinks": {"details": []}}
    assert "App Store" not in page.text  # no App Store link until IOS_APP_STORE_URL is set


async def test_share_links_on_ios(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "apple_team_id", "ABCDE12345")
    monkeypatch.setattr(settings, "ios_app_store_url", "https://apps.apple.com/app/id1234567890")

    association = await client.get("/.well-known/apple-app-site-association")
    assert association.status_code == 200 and association.headers["content-type"] == "application/json"
    assert association.json() == {
        "applinks": {"details": [{"appIDs": ["ABCDE12345.com.sportspot.app"], "components": [{"/": "/l/*"}]}]}
    }

    org = await register(client)
    league = await make_league(client, org["headers"], teams=2)
    iphone = "Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"
    page = await client.get(f"/l/{league['id']}", headers={"User-Agent": iphone})
    assert f'href="sportspot://leagues/{league["id"]}"' in page.text
    assert 'href="https://apps.apple.com/app/id1234567890">Download on the App Store' in page.text
    assert "Google Play" in page.text and "User-Agent" in page.headers["vary"]

    android = await client.get(f"/l/{league['id']}", headers={"User-Agent": "Mozilla/5.0 (Linux; Android 16)"})
    assert f"intent://leagues/{league['id']}#Intent" in android.text
