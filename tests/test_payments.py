import json
from datetime import timedelta

from httpx import AsyncClient
from sqlalchemy import update

from app.core.database import SessionFactory
from app.core.time import utcnow
from app.modules.bookings.jobs import expire_stale_holds
from app.modules.bookings.models import Booking
from tests.conftest import API, FakeGateway, local_dt, next_weekday_date, register, setup_venue


async def _online_venue(client: AsyncClient) -> dict:
    venue = await setup_venue(client, online=True)
    cid = venue["company"]["id"]
    resp = await client.post(f"{API}/owner/companies/{cid}/payments/onboarding", headers=venue["h"])
    assert resp.status_code == 200 and resp.json()["url"].startswith("https://")
    status = await client.get(f"{API}/owner/companies/{cid}/payments/status", headers=venue["h"])
    assert status.json() == {"connected": True, "charges_enabled": True}
    return venue


async def _webhook(client: AsyncClient, event_id: str, event_type: str, obj: dict, signature: str = "valid"):
    body = json.dumps({"id": event_id, "type": event_type, "data": {"object": obj}})
    return await client.post(
        f"{API}/payments/stripe/webhook",
        content=body,
        headers={"Stripe-Signature": signature, "Content-Type": "application/json"},
    )


async def _book_online(client: AsyncClient, venue: dict, player: dict, hour: int = 18) -> dict:
    payload = {
        "field_id": venue["field"]["id"],
        "start_at": local_dt(next_weekday_date(), hour).isoformat(),
        "payment_method": "online",
    }
    resp = await client.post(f"{API}/bookings", headers=player["headers"], json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_online_booking_flow(client: AsyncClient, gateway: FakeGateway):
    venue = await _online_venue(client)
    player = await register(client)
    created = await _book_online(client, venue, player)
    booking, payment = created["booking"], created["payment"]
    assert booking["status"] == "pending_payment" and booking["hold_expires_at"]
    assert payment["payment_intent_client_secret"] == "pi_1_secret"
    assert payment["amount_cents"] == 4000
    intent = gateway.intents["pi_1"]
    assert intent["amount_cents"] == 4000 and intent["destination_account"] == "acct_test"

    # The slot is held while paying
    day = next_weekday_date().isoformat()
    slots = (await client.get(f"{API}/fields/{venue['field']['id']}/availability", params={"date": day})).json()[
        "slots"
    ]
    assert next(s for s in slots if s["local_start"].startswith("18"))["status"] == "booked"

    # Payment sheet can be reopened
    resumed = await client.post(f"{API}/bookings/{booking['id']}/payment", headers=player["headers"])
    assert resumed.status_code == 200

    # Forged webhook is rejected, real one confirms
    forged = await _webhook(client, "evt_x", "payment_intent.succeeded", {"id": "pi_1", "amount_received": 4000}, "bad")
    assert forged.status_code == 422
    ok = await _webhook(client, "evt_1", "payment_intent.succeeded", {"id": "pi_1", "amount_received": 4000})
    assert ok.status_code == 200
    again = await _webhook(client, "evt_1", "payment_intent.succeeded", {"id": "pi_1", "amount_received": 4000})
    assert again.status_code == 200  # duplicate delivery is a no-op

    confirmed = (await client.get(f"{API}/bookings/{booking['id']}", headers=player["headers"])).json()
    assert confirmed["status"] == "confirmed" and confirmed["payment_status"] == "paid"

    # Cancelling a paid booking refunds it in full
    cancelled = await client.post(f"{API}/bookings/{booking['id']}/cancel", headers=player["headers"], json={})
    assert cancelled.json()["payment_status"] == "refunded"
    assert gateway.refunds == [("pi_1", 4000)]


async def test_wrong_amount_does_not_confirm(client: AsyncClient, gateway: FakeGateway):
    venue = await _online_venue(client)
    player = await register(client)
    created = await _book_online(client, venue, player)
    await _webhook(client, "evt_2", "payment_intent.succeeded", {"id": "pi_1", "amount_received": 1})
    booking = (await client.get(f"{API}/bookings/{created['booking']['id']}", headers=player["headers"])).json()
    assert booking["status"] == "pending_payment"


async def test_expired_hold_releases_slot_and_late_payment_is_refunded(client: AsyncClient, gateway: FakeGateway):
    venue = await _online_venue(client)
    slow, fast = await register(client), await register(client)
    created = await _book_online(client, venue, slow)

    async with SessionFactory() as session, session.begin():
        await session.execute(update(Booking).values(hold_expires_at=utcnow() - timedelta(minutes=1)))
    assert await expire_stale_holds() == 1
    assert gateway.canceled == ["pi_1"]

    # Someone else books the released slot, on site
    payload = {
        "field_id": venue["field"]["id"],
        "start_at": created["booking"]["start_at"],
        "payment_method": "on_site",
    }
    assert (await client.post(f"{API}/bookings", headers=fast["headers"], json=payload)).status_code == 201

    # The slow payer's payment still went through: it must be refunded, not double-book
    await _webhook(client, "evt_3", "payment_intent.succeeded", {"id": "pi_1", "amount_received": 4000})
    booking = (await client.get(f"{API}/bookings/{created['booking']['id']}", headers=slow["headers"])).json()
    assert booking["status"] == "expired" and booking["payment_status"] == "refunded"
    assert gateway.refunds == [("pi_1", None)]


async def test_pending_payment_limit(client: AsyncClient, gateway: FakeGateway):
    venue = await _online_venue(client)
    player = await register(client)
    for hour in (10, 11, 12):
        await _book_online(client, venue, player, hour)
    payload = {
        "field_id": venue["field"]["id"],
        "start_at": local_dt(next_weekday_date(), 13).isoformat(),
        "payment_method": "online",
    }
    resp = await client.post(f"{API}/bookings", headers=player["headers"], json=payload)
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "too_many_pending_payments"


async def test_account_updated_webhook(client: AsyncClient, gateway: FakeGateway):
    venue = await _online_venue(client)
    await _webhook(client, "evt_4", "account.updated", {"id": "acct_test", "charges_enabled": False})
    company = (await client.get(f"{API}/owner/companies/{venue['company']['id']}", headers=venue["h"])).json()
    assert company["stripe_charges_enabled"] is False and company["online_payment_available"] is False


async def test_cancelling_after_a_partial_refund_returns_the_rest(client: AsyncClient, gateway: FakeGateway):
    venue = await _online_venue(client)
    player = await register(client)
    created = await _book_online(client, venue, player)
    await _webhook(client, "evt_p1", "payment_intent.succeeded", {"id": "pi_1", "amount_received": 4000})
    # The venue refunded 10 € from the Stripe dashboard.
    await _webhook(client, "evt_p2", "charge.refunded", {"payment_intent": "pi_1", "amount_refunded": 1000})

    resp = await client.post(
        f"{API}/owner/bookings/{created['booking']['id']}/cancel", headers=venue["h"], json={"reason": "Pitch flooded"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["payment_status"] == "refunded"
    assert gateway.refunds == [("pi_1", 3000)]  # only what the player hasn't had back yet


async def test_an_unfinished_payment_does_not_block_account_deletion(client: AsyncClient, gateway: FakeGateway):
    venue = await _online_venue(client)
    player = await register(client)
    await _book_online(client, venue, player)
    resp = await client.post(f"{API}/me/delete", headers=player["headers"], json={"password": "Secret123"})
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "has_upcoming_bookings"  # still paying

    async with SessionFactory() as session, session.begin():
        await session.execute(update(Booking).values(hold_expires_at=utcnow() - timedelta(minutes=1)))
    # The hold ran out (the app shows it as expired); the hourly job hasn't tidied it up yet.
    resp = await client.post(f"{API}/me/delete", headers=player["headers"], json={"password": "Secret123"})
    assert resp.status_code == 204, resp.text
