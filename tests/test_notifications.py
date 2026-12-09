"""Push notifications: devices, who gets what, timing (quiet hours, daytime window, caps),
batching, reminders, the inbox and settings."""

import secrets
from datetime import UTC, datetime, time, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.core.after_commit import wait_for_after_commit_tasks
from app.core.config import get_settings
from app.core.database import SessionFactory
from app.modules.bookings.models import Booking
from app.modules.notifications.catalog import SPECS, NotificationType
from app.modules.notifications.dispatcher import dispatch_due
from app.modules.notifications.messages import render
from app.modules.notifications.models import DeliveryStatus, Notification, PushDevice
from app.modules.notifications.policy import QuietHours, next_delivery_time, zone
from app.modules.notifications.scheduler import queue_booking_reminders, queue_match_reminders, queue_review_prompts
from tests.conftest import API, local_dt, next_weekday_date, pushes, register, setup_venue
from tests.test_leagues import make_league, schedule

ATHENS = zone("Europe/Athens")


def _token() -> str:
    return "fcm_" + secrets.token_urlsafe(48)


def midday_zone() -> str:
    """A time zone where it is midday right now, so daytime-only messages can be sent whenever tests run."""
    offset = 12 - datetime.now(UTC).hour
    return f"Etc/GMT{-offset:+d}"  # POSIX sign: Etc/GMT-2 is UTC+2


async def add_device(
    client: AsyncClient, account: dict[str, Any], *, quiet: bool = False, daytime: bool = False
) -> str:
    """Registers a phone in Athens, or with [daytime] in a zone where it is midday now."""
    token = _token()
    resp = await client.put(
        f"{API}/me/push-devices",
        headers=account["headers"],
        json={"token": token, "app_version": "1.0.0", "timezone": midday_zone() if daytime else "Europe/Athens"},
    )
    assert resp.status_code == 204, resp.text
    if not quiet:  # tests must not depend on the time of day they run at
        resp = await client.patch(
            f"{API}/me/notification-settings", headers=account["headers"], json={"quiet_hours_enabled": False}
        )
        assert resp.status_code == 200, resp.text
    return token


async def delivered() -> list[dict[str, str]]:
    await wait_for_after_commit_tasks()
    await dispatch_due()
    return [m.data for m in pushes().sent]


def sent_to(token: str) -> list[dict[str, str]]:
    return [m.data for m in pushes().sent if m.token == token]


async def book(client: AsyncClient, venue: dict[str, Any], player: dict[str, Any], hour: int = 20) -> dict[str, Any]:
    resp = await client.post(
        f"{API}/bookings",
        headers=player["headers"],
        json={
            "field_id": venue["field"]["id"],
            "start_at": local_dt(next_weekday_date(), hour).isoformat(),
            "payment_method": "on_site",
        },
    )
    assert resp.status_code == 201, resp.text
    return dict(resp.json()["booking"])


# --- Timing rules ---------------------------------------------------------------------------------


def _at(hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 3, 10, hour, minute, tzinfo=ATHENS).astimezone(UTC)


QUIET = QuietHours(True, time(23, 0), time(8, 0))


def test_quiet_hours_hold_high_priority_until_morning() -> None:
    spec = SPECS[NotificationType.VENUE_NEW_BOOKING]
    assert next_delivery_time(_at(14), spec, QUIET, ATHENS) == _at(14)
    assert next_delivery_time(_at(23, 30), spec, QUIET, ATHENS) == _at(8) + timedelta(days=1)
    assert next_delivery_time(_at(3), spec, QUIET, ATHENS) == _at(8)
    assert next_delivery_time(_at(3), spec, QuietHours(False, time(23), time(8)), ATHENS) == _at(3)


def test_critical_and_own_actions_ignore_quiet_hours() -> None:
    assert next_delivery_time(_at(3), SPECS[NotificationType.NEW_SIGN_IN], QUIET, ATHENS) == _at(3)
    assert next_delivery_time(_at(3), SPECS[NotificationType.BOOKING_CANCELLED], QUIET, ATHENS) == _at(3)
    assert next_delivery_time(_at(3), SPECS[NotificationType.BOOKING_CONFIRMED], QUIET, ATHENS) == _at(3)


def test_low_priority_only_in_the_daytime() -> None:
    spec = SPECS[NotificationType.REVIEW_PROMPT]
    off = QuietHours(False, time(23), time(8))
    assert next_delivery_time(_at(8), spec, off, ATHENS) == _at(9)
    assert next_delivery_time(_at(21, 30), spec, off, ATHENS) == _at(9) + timedelta(days=1)
    # Quiet hours until 10:00 push it further than the daytime window.
    late = QuietHours(True, time(22), time(10))
    assert next_delivery_time(_at(8), spec, late, ATHENS) == _at(10)


def test_every_type_renders_in_both_languages() -> None:
    now = datetime.now(UTC)
    booking = {
        "booking_id": "b",
        "company_id": "c",
        "reference": "AB12CD",
        "venue": "Arena",
        "field": "Pitch 1",
        "start": (now + timedelta(days=1)).isoformat(),
        "end": (now + timedelta(days=1, hours=1)).isoformat(),
        "tz": "Europe/Athens",
        "cancel_hours": 24,
        "customer": "Maria P.",
        "price": "40.00 EUR",
        "paid_online": True,
        "reason": "Pitch maintenance",
        "refunded": True,
    }
    item = {"match_id": "m", "home": "Lions", "away": "Tigers", "home_score": 2, "away_score": 1}
    samples: dict[NotificationType, dict[str, Any]] = {
        NotificationType.BOOKING_CONFIRMED: booking,
        NotificationType.BOOKING_CANCELLED: booking,
        NotificationType.BOOKING_REMINDER_DAY: booking,
        NotificationType.BOOKING_REMINDER_SOON: booking,
        NotificationType.VENUE_NEW_BOOKING: booking,
        NotificationType.VENUE_BOOKING_CANCELLED: booking,
        NotificationType.REVIEW_PROMPT: {"company_id": "c", "venue": "Arena"},
        NotificationType.REVIEW_REPLY: {"company_id": "c", "venue": "Arena", "excerpt": "Thanks!"},
        NotificationType.VENUE_PAYOUTS_READY: {"company_id": "c", "venue": "Arena"},
        NotificationType.VENUE_NEW_REVIEW: {"company_id": "c", "venue": "Arena", "rating": 4, "author": "Nikos K."},
        NotificationType.LEAGUE_FIXTURES: {"league_id": "l", "league": "Cup", "items": []},
        NotificationType.MATCH_CHANGED: {
            "league_id": "l",
            "league": "Cup",
            "tz": "Europe/Athens",
            "items": [{**item, "kickoff": now.isoformat(), "status": "scheduled", "location": None}],
        },
        NotificationType.MATCH_REMINDER: {
            "match_id": "m",
            "league_id": "l",
            "league": "Cup",
            "home": "Lions",
            "away": "Tigers",
            "kickoff": now.isoformat(),
            "tz": "Europe/Athens",
        },
        NotificationType.MATCH_RESULTS: {"league_id": "l", "league": "Cup", "items": [item, {**item, "match_id": "n"}]},
        NotificationType.NEW_SIGN_IN: {"device": "Pixel 9"},
        NotificationType.SECURITY: {"event": "provider_linked", "detail": "google"},
    }
    assert set(samples) == set(NotificationType)
    for kind, data in samples.items():
        for locale in ("en", "el"):
            rendered = render(kind, data, locale, now)
            assert rendered.title and rendered.body and rendered.link.startswith("sportspot://")
    assert render(NotificationType.MATCH_RESULTS, samples[NotificationType.MATCH_RESULTS], "en", now).title == (
        "Cup: 2 new results"
    )
    assert "Αύριο" in render(NotificationType.BOOKING_CONFIRMED, booking, "el", now).body


# --- Devices --------------------------------------------------------------------------------------


async def test_device_registration_is_validated_and_moves_between_accounts(client: AsyncClient) -> None:
    alice, bob = await register(client), await register(client)
    resp = await client.put(f"{API}/me/push-devices", json={"token": _token()})
    assert resp.status_code == 401
    for bad in ("short", "x" * 600, "has spaces and <script>" + "a" * 40):
        resp = await client.put(f"{API}/me/push-devices", headers=alice["headers"], json={"token": bad})
        assert resp.status_code == 422
    resp = await client.put(
        f"{API}/me/push-devices", headers=alice["headers"], json={"token": _token(), "user_id": bob["user"]["id"]}
    )
    assert resp.status_code == 422  # unknown fields rejected

    token = await add_device(client, alice)
    resp = await client.put(f"{API}/me/push-devices", headers=bob["headers"], json={"token": token})
    assert resp.status_code == 204
    async with SessionFactory() as session:
        device = await session.scalar(select(PushDevice).where(PushDevice.token == token))
        assert device is not None and str(device.user_id) == bob["user"]["id"]


async def test_signing_out_removes_the_device(client: AsyncClient) -> None:
    player = await register(client)
    await add_device(client, player)
    resp = await client.post(f"{API}/auth/logout", json={"refresh_token": player["refresh_token"]})
    assert resp.status_code == 204
    async with SessionFactory() as session:
        assert await session.scalar(select(PushDevice)) is None


async def test_uninstalled_app_token_is_forgotten(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    token = await add_device(client, player)
    pushes().invalid.add(token)
    await book(client, venue, player)
    await delivered()
    async with SessionFactory() as session:
        assert await session.scalar(select(PushDevice).where(PushDevice.token == token)) is None
        n = await session.scalar(select(Notification).where(Notification.type == "booking_confirmed"))
        assert n is not None and n.status is DeliveryStatus.STORED  # still in the inbox


# --- Bookings -------------------------------------------------------------------------------------


async def test_booking_notifies_player_and_venue_and_cancellation_notifies_the_other_side(
    client: AsyncClient,
) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    player_token = await add_device(client, player)
    owner_token = await add_device(client, venue["owner"])

    booking = await book(client, venue, player)
    await delivered()
    (confirmed,) = sent_to(player_token)
    assert confirmed["type"] == "booking_confirmed" and confirmed["category"] == "bookings"
    assert confirmed["link"] == f"sportspot://bookings/{booking['id']}"
    assert booking["reference"] in confirmed["body"]
    (new_booking,) = sent_to(owner_token)
    assert new_booking["type"] == "venue_new_booking" and "Pitch 1" in new_booking["title"]
    assert new_booking["tag"] == confirmed["tag"] == f"booking:{booking['id']}"

    resp = await client.post(f"{API}/bookings/{booking['id']}/cancel", headers=player["headers"], json={})
    assert resp.status_code == 200, resp.text
    await delivered()
    assert [m["type"] for m in sent_to(owner_token)] == ["venue_new_booking", "venue_booking_cancelled"]
    assert len(sent_to(player_token)) == 1  # the player cancelled: no push about their own action


async def test_venue_cancellation_is_critical_and_explains_why(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    token = await add_device(client, player, quiet=True)  # quiet hours on: a cancellation still goes out
    booking = await book(client, venue, player)
    resp = await client.post(
        f"{API}/owner/bookings/{booking['id']}/cancel", headers=venue["h"], json={"reason": "Pitch flooded"}
    )
    assert resp.status_code == 200, resp.text
    await delivered()
    cancelled = [m for m in sent_to(token) if m["type"] == "booking_cancelled"]
    assert len(cancelled) == 1 and "Pitch flooded" in cancelled[0]["body"]


async def test_greek_text_for_greek_app(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    resp = await client.put(
        f"{API}/me/push-devices",
        headers={**player["headers"], "Accept-Language": "el-GR,el;q=0.9"},
        json={"token": (token := _token())},
    )
    assert resp.status_code == 204
    await book(client, venue, player)
    await delivered()
    assert sent_to(token)[0]["title"] == "Η κράτηση επιβεβαιώθηκε"


async def test_disabled_category_goes_to_the_inbox_only(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    token = await add_device(client, player)
    resp = await client.patch(
        f"{API}/me/notification-settings",
        headers=player["headers"],
        json={"categories": {"bookings": False, "account": False}},
    )
    assert resp.status_code == 200
    categories = {c["category"]: c for c in resp.json()["categories"]}
    assert categories["bookings"]["enabled"] is False
    assert categories["account"] == {"category": "account", "enabled": True, "locked": True}
    assert "venue_bookings" not in categories  # owner categories only for owners

    await book(client, venue, player)
    await delivered()
    assert sent_to(token) == []
    inbox = (await client.get(f"{API}/me/notifications", headers=player["headers"])).json()
    assert [n["type"] for n in inbox["items"]] == ["booking_confirmed"]


async def test_hourly_cap(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "push_hourly_cap", 2)
    venue = await setup_venue(client)
    token = await add_device(client, venue["owner"])
    for hour in (10, 12, 14):
        await book(client, venue, await register(client), hour)
    await delivered()
    assert len(sent_to(token)) == 2
    unread = (await client.get(f"{API}/me/notifications/unread-count", headers=venue["h"])).json()
    assert unread == {"unread": 3}  # the third one is in the inbox


async def test_reminders_are_sent_once_and_withdrawn_on_cancellation(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    token = await add_device(client, player)
    soon = await book(client, venue, player)
    tomorrow = await book(client, venue, player, hour=22)
    now = datetime.now(UTC)
    async with SessionFactory() as session, session.begin():
        # Both booked days ago; one starts in 90 minutes, the other in 23 hours.
        for bid, start in ((soon["id"], now + timedelta(minutes=90)), (tomorrow["id"], now + timedelta(hours=23))):
            await session.execute(
                update(Booking)
                .where(Booking.id == bid)
                .values(created_at=now - timedelta(days=3), start_at=start, end_at=start + timedelta(hours=1))
            )
    await queue_booking_reminders()
    await queue_booking_reminders()  # several workers or runs: still once
    async with SessionFactory() as session, session.begin():
        # Hold the day-before reminder (as quiet hours would) so the cancellation can withdraw it.
        await session.execute(
            update(Notification)
            .where(Notification.type == "booking_reminder_day")
            .values(deliver_after=now + timedelta(hours=1))
        )
    await delivered()
    reminders = [m for m in sent_to(token) if m["type"].startswith("booking_reminder")]
    assert [m["type"] for m in reminders] == ["booking_reminder_soon"]
    assert reminders[0]["link"].endswith(soon["id"])

    resp = await client.post(
        f"{API}/owner/bookings/{tomorrow['id']}/cancel", headers=venue["h"], json={"reason": "Closed for a tournament"}
    )
    assert resp.status_code == 200, resp.text
    async with SessionFactory() as session:
        status = await session.scalar(select(Notification.status).where(Notification.type == "booking_reminder_day"))
        assert status is DeliveryStatus.CANCELLED


async def test_review_prompt_after_the_game_once_per_venue(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    token = await add_device(client, player)
    # Review prompts only arrive in the daytime: use a time zone where it is midday now.
    resp = await client.put(
        f"{API}/me/push-devices",
        headers=player["headers"],
        json={"token": token, "timezone": midday_zone()},
    )
    assert resp.status_code == 204
    first, second = await book(client, venue, player, 10), await book(client, venue, player, 12)
    now = datetime.now(UTC)
    async with SessionFactory() as session, session.begin():
        for i, bid in enumerate((first["id"], second["id"])):
            start = now - timedelta(hours=3 + 2 * i)
            await session.execute(
                update(Booking).where(Booking.id == bid).values(start_at=start, end_at=start + timedelta(hours=1))
            )
    await queue_review_prompts()
    await queue_review_prompts()
    await delivered()
    prompts = [m for m in sent_to(token) if m["type"] == "review_prompt"]
    assert len(prompts) == 1  # two games at the same venue: one prompt
    assert prompts[0]["link"] == f"sportspot://venues/{venue['company']['id']}/reviews?write=1"


# --- Leagues --------------------------------------------------------------------------------------


async def test_follow_league_results_are_batched(client: AsyncClient) -> None:
    org = await register(client)
    fan = await register(client)
    token = await add_device(client, fan, daytime=True)  # league news is sent in the daytime only
    league = await make_league(client, org["headers"])
    resp = await client.put(f"{API}/leagues/{league['id']}/follow", headers=fan["headers"])
    assert resp.status_code == 204
    assert (await client.get(f"{API}/leagues/{league['id']}", headers=fan["headers"])).json()["is_following"]

    matches = await schedule(client, org["headers"], league["id"])
    for match in matches[:3]:
        resp = await client.post(
            f"{API}/league-matches/{match['id']}/walkover", headers=org["headers"], json={"winner": "home"}
        )
        assert resp.status_code == 200, resp.text
    resp = await client.delete(f"{API}/league-matches/{matches[2]['id']}/result", headers=org["headers"])
    assert resp.status_code == 200, resp.text

    assert await delivered() == []  # waiting for the batch window
    async with SessionFactory() as session, session.begin():
        await session.execute(
            update(Notification)
            .where(Notification.status == DeliveryStatus.PENDING)
            .values(deliver_after=datetime.now(UTC))
        )
    await delivered()
    types = sorted(m["type"] for m in sent_to(token))
    assert types == ["league_fixtures", "match_results"]
    results = next(m for m in sent_to(token) if m["type"] == "match_results")
    assert results["title"] == "Sunday League: 2 new results"  # the cleared one was withdrawn
    assert results["link"] == f"sportspot://leagues/{league['id']}"

    resp = await client.delete(f"{API}/leagues/{league['id']}/follow", headers=fan["headers"])
    assert resp.status_code == 204


async def test_team_followers_get_match_day_reminders(client: AsyncClient) -> None:
    org = await register(client)
    fan = await register(client)
    token = await add_device(client, fan, daytime=True)  # league news is sent in the daytime only
    league = await make_league(client, org["headers"], teams=2)
    team = league["team_list"][0]
    resp = await client.put(f"{API}/league-teams/{team['id']}/follow", headers=fan["headers"])
    assert resp.status_code == 204
    assert (await client.get(f"{API}/league-teams/{team['id']}", headers=fan["headers"])).json()["is_following"]
    (match,) = await schedule(client, org["headers"], league["id"])
    kickoff = datetime.now(UTC) + timedelta(hours=2)
    resp = await client.patch(
        f"{API}/league-matches/{match['id']}", headers=org["headers"], json={"scheduled_at": kickoff.isoformat()}
    )
    assert resp.status_code == 200, resp.text
    await queue_match_reminders()
    async with SessionFactory() as session, session.begin():
        await session.execute(
            update(Notification)
            .where(Notification.status == DeliveryStatus.PENDING)
            .values(deliver_after=datetime.now(UTC))
        )
    await delivered()
    types = sorted(m["type"] for m in sent_to(token))
    assert types == ["league_fixtures", "match_changed", "match_reminder"]


async def test_unknown_league_cannot_be_followed(client: AsyncClient) -> None:
    fan = await register(client)
    resp = await client.put(f"{API}/leagues/00000000-0000-0000-0000-000000000000/follow", headers=fan["headers"])
    assert resp.status_code == 404


# --- Account --------------------------------------------------------------------------------------


async def test_new_sign_in_alerts_other_devices(client: AsyncClient) -> None:
    player = await register(client)
    token = await add_device(client, player, quiet=True)
    resp = await client.post(
        f"{API}/auth/login",
        json={"email": player["email"], "password": "Secret123", "device_name": "Pixel 9"},
    )
    assert resp.status_code == 200, resp.text
    await delivered()
    (alert,) = sent_to(token)
    assert alert["type"] == "new_sign_in" and "Pixel 9" in alert["body"]
    assert alert["link"] == "sportspot://account/security"


# --- Inbox ----------------------------------------------------------------------------------------


async def test_inbox_read_state_is_private(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    await add_device(client, player)
    await book(client, venue, player)
    await delivered()
    h = player["headers"]
    inbox = (await client.get(f"{API}/me/notifications", headers=h)).json()
    assert inbox["total"] == 1 and inbox["items"][0]["read"] is False
    nid = inbox["items"][0]["id"]

    stranger = await register(client)
    resp = await client.post(f"{API}/me/notifications/{nid}/read", headers=stranger["headers"])
    assert resp.status_code == 404
    resp = await client.post(f"{API}/me/notifications/{nid}/read", headers=h)
    assert resp.status_code == 204
    assert (await client.get(f"{API}/me/notifications/unread-count", headers=h)).json() == {"unread": 0}
    resp = await client.post(f"{API}/me/notifications/read-all", headers=h)
    assert resp.status_code == 204
