"""Push notifications: devices, who gets what, timing (quiet hours, daytime window, caps),
batching, reminders, the inbox and settings."""

import secrets
import uuid
from datetime import UTC, datetime, time, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.core.after_commit import wait_for_after_commit_tasks
from app.core.config import get_settings
from app.core.database import SessionFactory
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.notifications.catalog import SPECS, NotificationType
from app.modules.notifications.dispatcher import dispatch_due
from app.modules.notifications.events import booking_data
from app.modules.notifications.messages import render
from app.modules.notifications.models import DeliveryStatus, Notification, PushDevice
from app.modules.notifications.policy import QuietHours, next_delivery_time, zone
from app.modules.notifications.push import PushMessage, apns_config, fcm_message
from app.modules.notifications.scheduler import (
    evening_before,
    queue_booking_reminders,
    queue_match_reminders,
    queue_review_prompts,
)
from app.modules.notifications.service import notify
from tests.conftest import API, local_dt, next_weekday_date, pushes, register, setup_venue
from tests.test_leagues import make_league, schedule

ATHENS = zone("Europe/Athens")


def _token() -> str:
    return "fcm_" + secrets.token_urlsafe(48)


def midday_zone() -> str:
    """A time zone where it is about noon right now, so tests never depend on the time of day they
    run at: low-priority messages only go out in the daytime, and quiet hours hold the rest."""
    offset = 12 - datetime.now(UTC).hour  # -11 ... +12, all valid Etc/GMT zones (sign inverted)
    return f"Etc/GMT{-offset:+d}"


async def add_device(client: AsyncClient, account: dict[str, Any], *, quiet: bool = False) -> str:
    token = _token()
    resp = await client.put(
        f"{API}/me/push-devices",
        headers=account["headers"],
        json={"token": token, "app_version": "1.0.0", "timezone": midday_zone()},
    )
    assert resp.status_code == 204, resp.text
    if not quiet:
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


async def release_pending() -> None:
    """Fast-forward: everything waiting (batch or throttle window) is due now."""
    async with SessionFactory() as session, session.begin():
        await session.execute(
            update(Notification)
            .where(Notification.status == DeliveryStatus.PENDING)
            .values(deliver_after=datetime.now(UTC))
        )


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
        NotificationType.VENUE_WEEKLY_SUMMARY: {
            "company_id": "c",
            "venue": "Arena",
            "week_start": "2026-12-07",
            "bookings": 42,
            "revenue": "1,260 EUR",
            "revenue_change": 12,
            "occupancy": 68,
            "to_collect": "90 EUR",
        },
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
        NotificationType.LEAGUE_INVITE: {
            "invite_id": "i",
            "league_id": "l",
            "league": "Cup",
            "by": "Nikos K.",
            "role": "coordinator",
        },
        NotificationType.LEAGUE_JOIN_REQUEST: {
            "league_id": "l",
            "league": "Cup",
            "items": [{"request_id": "r", "team": "Lions", "by": "Maria P."}],
        },
        NotificationType.LEAGUE_JOIN_ANSWERED: {
            "league_id": "l",
            "league": "Cup",
            "team": "Lions",
            "approved": False,
            "reason": None,
        },
        NotificationType.LEAGUE_COORDINATOR_LEFT: {"league_id": "l", "league": "Cup", "name": "Nikos K."},
        NotificationType.LEAGUE_REMOVED: {"league_id": "l", "league": "Cup", "public": False},
        NotificationType.LEAGUE_ROLE_REMOVED: {"league_id": "l", "league": "Cup", "by": "Nikos K."},
        NotificationType.LEAGUE_COORDINATORS: {
            "league_id": "l",
            "league": "Cup",
            "items": [
                {"user_id": "a", "name": "Maria P.", "change": "joined", "role": "coordinator"},
                {"user_id": "b", "name": "Nikos K.", "change": "stepped_down", "role": "member"},
            ],
        },
        NotificationType.NEW_SIGN_IN: {"device": "Pixel 9"},
        NotificationType.SECURITY: {"event": "provider_linked", "detail": "google"},
        NotificationType.DEAL_NEARBY: {
            "promotion_id": "p",
            "company_id": "c",
            "venue": "Arena",
            "name": "Quiet afternoons",
            "percent": 20,
            "amount": None,
            "when_en": "Mon–Fri 14:00–17:00",
            "when_el": "Δευ–Παρ 14:00–17:00",
        },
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
    # Collected and corrected variants.
    many = {"company_id": "c", "venue": "Arena", "tz": "Europe/Athens", "items": [booking, booking, booking, booking]}
    assert render(NotificationType.VENUE_NEW_BOOKING, many, "en", now).body.endswith("and 1 more")
    assert render(NotificationType.VENUE_BOOKING_CANCELLED, many, "el", now).title == "4 ακυρώσεις · Arena"
    reviews = {
        "company_id": "c",
        "venue": "Arena",
        "items": [{"rating": 5, "author": "A"}, {"rating": 4, "author": "B"}],
    }
    assert "4.5" in render(NotificationType.VENUE_NEW_REVIEW, reviews, "en", now).body
    fixed = {"league_id": "l", "league": "Cup", "items": [{**item, "corrected": True}]}
    assert render(NotificationType.MATCH_RESULTS, fixed, "en", now).title == "Result corrected: Lions 2–1 Tigers"
    updated = {"league_id": "l", "league": "Cup", "items": [], "updated": True}
    assert render(NotificationType.LEAGUE_FIXTURES, updated, "el", now).title == "Cup: το πρόγραμμα άλλαξε"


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


async def test_a_busy_evening_is_one_push_then_a_summary(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    owner_token = await add_device(client, venue["owner"])
    for hour in (10, 12, 14):
        await book(client, venue, await register(client), hour)
    await delivered()
    (first,) = sent_to(owner_token)  # the first one at once, the rest collected
    assert first["title"] == "New booking · Pitch 1"

    await release_pending()  # the 10-minute window ends
    await delivered()
    first, summary = sent_to(owner_token)
    assert summary["title"] == "2 new bookings · Arena Sports" and "Pitch 1" in summary["body"]
    assert summary["link"] == "sportspot://owner/bookings"
    inbox = (await client.get(f"{API}/me/notifications", headers=venue["h"])).json()
    assert len(inbox["items"]) == 2


async def test_a_booking_while_the_last_push_is_still_sending_waits_for_the_window(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    await add_device(client, venue["owner"])
    await book(client, venue, await register(client), 10)
    await wait_for_after_commit_tasks()
    async with SessionFactory() as session, session.begin():  # a worker has claimed it, not sent it yet
        await session.execute(
            update(Notification)
            .where(
                Notification.user_id == uuid.UUID(venue["owner"]["user"]["id"]),
                Notification.status != DeliveryStatus.CANCELLED,
            )
            .values(status=DeliveryStatus.SENDING, claimed_at=datetime.now(UTC), delivered_at=None)
        )
    await book(client, venue, await register(client), 12)
    async with SessionFactory() as session:
        waiting = await session.scalar(
            select(Notification).where(
                Notification.user_id == uuid.UUID(venue["owner"]["user"]["id"]),
                Notification.status == DeliveryStatus.PENDING,
            )
        )
    assert waiting is not None and waiting.deliver_after > datetime.now(UTC) + timedelta(minutes=9)


async def test_booking_cancelled_before_the_venue_heard_of_it_is_never_mentioned(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    owner_token = await add_device(client, venue["owner"])
    first_player, second_player = await register(client), await register(client)
    await book(client, venue, first_player, 10)
    await delivered()
    second = await book(client, venue, second_player, 12)  # collected in the throttle window
    resp = await client.post(f"{API}/bookings/{second['id']}/cancel", headers=second_player["headers"], json={})
    assert resp.status_code == 200, resp.text
    await release_pending()
    await delivered()
    assert [m["type"] for m in sent_to(owner_token)] == ["venue_new_booking"]  # no "new" + "cancelled" noise


async def test_venue_cancellation_is_critical_and_explains_why(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    token = await add_device(client, player, quiet=True)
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
    player = await register(client)
    token = await add_device(client, player)
    for hour in (10, 12, 14):
        await book(client, venue, player, hour)
    await delivered()
    assert len(sent_to(token)) == 2
    unread = (await client.get(f"{API}/me/notifications/unread-count", headers=player["headers"])).json()
    assert unread == {"unread": 3, "unseen": 3}  # the third one is in the inbox


def test_day_before_reminder_goes_out_the_evening_before() -> None:
    game = datetime(2027, 3, 11, 9, 30, tzinfo=ATHENS)
    assert evening_before(game, ATHENS) == datetime(2027, 3, 10, 19, 0, tzinfo=ATHENS)
    late = datetime(2027, 3, 11, 23, 30, tzinfo=ATHENS)
    assert evening_before(late, ATHENS) == datetime(2027, 3, 10, 19, 0, tzinfo=ATHENS)


async def test_reminders_are_sent_once_and_withdrawn_on_cancellation(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    token = await add_device(client, player)
    soon = await book(client, venue, player)
    tonight = await book(client, venue, player, hour=22)
    last_minute = await book(client, venue, player, hour=12)
    now = datetime.now(UTC)
    async with SessionFactory() as session, session.begin():
        # Booked days ago: one starts in 90 minutes, one tonight (its evening-before moment has
        # passed). The third was booked just now for tonight: no "day before" reminder for it.
        for bid, start, created in (
            (soon["id"], now + timedelta(minutes=90), now - timedelta(days=3)),
            (tonight["id"], now + timedelta(hours=9), now - timedelta(days=3)),
            (last_minute["id"], now + timedelta(hours=10), now),
        ):
            await session.execute(
                update(Booking)
                .where(Booking.id == bid)
                .values(created_at=created, start_at=start, end_at=start + timedelta(hours=1))
            )
    await queue_booking_reminders()
    await queue_booking_reminders()  # several workers or runs: still once
    async with SessionFactory() as session, session.begin():
        day = (await session.scalars(select(Notification).where(Notification.type == "booking_reminder_day"))).all()
        assert [n.data["booking_id"] for n in day] == [tonight["id"]]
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
        f"{API}/owner/bookings/{tonight['id']}/cancel", headers=venue["h"], json={"reason": "Closed for a tournament"}
    )
    assert resp.status_code == 200, resp.text
    async with SessionFactory() as session:
        status = await session.scalar(select(Notification.status).where(Notification.type == "booking_reminder_day"))
        assert status is DeliveryStatus.CANCELLED


async def test_reminder_for_a_booking_cancelled_meanwhile_is_never_sent(client: AsyncClient) -> None:
    """Even if a cancellation slipped past the withdrawal, the last check before sending catches it."""
    venue = await setup_venue(client)
    player = await register(client)
    token = await add_device(client, player)
    booking = await book(client, venue, player)
    await delivered()
    async with SessionFactory() as session, session.begin():
        b = await session.get(Booking, uuid.UUID(booking["id"]))
        assert b is not None
        await session.refresh(b, ["field", "company"])
        await notify(session, b.user_id, NotificationType.BOOKING_REMINDER_SOON, booking_data(b))  # type: ignore[arg-type]
        b.status = BookingStatus.CANCELLED  # e.g. a direct database fix by support
    await delivered()
    assert [m["type"] for m in sent_to(token)] == ["booking_confirmed"]


async def test_review_prompt_after_the_game_once_per_venue(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    token = await add_device(client, player)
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
    token = await add_device(client, fan)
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

    # The organizer fixes a score after followers saw it: they hear about the correction.
    resp = await client.post(
        f"{API}/league-matches/{matches[0]['id']}/walkover", headers=org["headers"], json={"winner": "away"}
    )
    assert resp.status_code == 200, resp.text
    await release_pending()
    await delivered()
    correction = sent_to(token)[-1]
    assert correction["type"] == "match_results" and correction["title"].startswith("Result corrected: ")

    resp = await client.delete(f"{API}/leagues/{league['id']}/follow", headers=fan["headers"])
    assert resp.status_code == 204


async def test_team_followers_get_match_day_reminders(client: AsyncClient) -> None:
    org = await register(client)
    fan = await register(client)
    token = await add_device(client, fan)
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


async def test_ios_devices_get_the_same_message_as_an_apns_alert(client: AsyncClient) -> None:
    player = await register(client)
    token = _token()
    resp = await client.put(
        f"{API}/me/push-devices", headers=player["headers"], json={"token": token, "platform": "ios"}
    )
    assert resp.status_code == 204, resp.text
    async with SessionFactory() as session:
        device = await session.scalar(select(PushDevice).where(PushDevice.token == token))
    assert device is not None and device.platform == "ios"
    resp = await client.put(
        f"{API}/me/push-devices", headers=player["headers"], json={"token": _token(), "platform": "windows"}
    )
    assert resp.status_code == 422

    resp = await client.post(f"{API}/auth/login", json={"email": player["email"], "password": "Secret123"})
    assert resp.status_code == 200
    await delivered()
    (message,) = [m for m in pushes().sent if m.token == token]
    assert message.platform == "ios" and message.data["type"] == "new_sign_in"


def test_fcm_message_per_platform() -> None:
    data = {"id": "1", "category": "bookings", "title": "Booked", "body": "Court 1, 18:00", "link": "", "tag": "b:42"}
    android = fcm_message(PushMessage("t", data, high_priority=True, ttl_seconds=600, collapse_key="booking:42"))
    assert android == {
        "token": "t",
        "data": data,
        "android": {"priority": "HIGH", "ttl": "600s", "collapse_key": "booking:42"},
    }

    ios = PushMessage("t", data, high_priority=False, ttl_seconds=600, collapse_key="booking:42", platform="ios")
    body = fcm_message(ios)
    assert "android" not in body and body["data"] == data  # the same keys reach the app on tap
    apns = apns_config(ios, now=1_000_000)
    assert apns["headers"] == {
        "apns-push-type": "alert",
        "apns-priority": "5",
        "apns-expiration": "1000600",
        "apns-collapse-id": "booking:42",
    }
    assert apns["payload"] == {
        "aps": {
            "alert": {"title": "Booked", "body": "Court 1, 18:00"},
            "sound": "default",
            "mutable-content": 1,
            "thread-id": "b:42",
        }
    }

    urgent = apns_config(
        PushMessage("t", data, high_priority=True, ttl_seconds=0, collapse_key="x" * 80, platform="ios")
    )
    headers = urgent["headers"]
    assert isinstance(headers, dict)
    assert headers["apns-priority"] == "10" and headers["apns-expiration"] == "0"
    assert len(headers["apns-collapse-id"].encode()) == 64  # APNs' limit, still stable per key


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
    assert (await client.get(f"{API}/me/notifications/unread-count", headers=h)).json() == {"unread": 0, "unseen": 0}
    resp = await client.post(f"{API}/me/notifications/read-all", headers=h)
    assert resp.status_code == 204


async def test_opening_the_inbox_clears_the_badge_but_keeps_entries_unread(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    h = player["headers"]
    await add_device(client, player)
    for hour in (10, 12):
        await book(client, venue, player, hour)
    await delivered()
    count = f"{API}/me/notifications/unread-count"
    assert (await client.get(count, headers=h)).json() == {"unread": 2, "unseen": 2}

    assert (await client.post(f"{API}/me/notifications/seen", headers=h)).status_code == 204
    assert (await client.get(count, headers=h)).json() == {"unread": 2, "unseen": 0}  # badge gone
    inbox = (await client.get(f"{API}/me/notifications", headers=h)).json()
    assert [item["read"] for item in inbox["items"]] == [False, False]  # still highlighted

    await book(client, venue, player, 14)  # something new arrives: the badge shows just that
    await delivered()
    assert (await client.get(count, headers=h)).json() == {"unread": 3, "unseen": 1}
    assert (await client.post(f"{API}/me/notifications/seen")).status_code == 401
