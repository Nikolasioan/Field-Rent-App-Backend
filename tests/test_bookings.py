import asyncio
from datetime import datetime, timedelta

from httpx import AsyncClient

from tests.conftest import API, TZ, local_dt, next_weekday_date, register, setup_venue


def _booking(field_id: str, start: datetime, **extra) -> dict:
    return {"field_id": field_id, "start_at": start.isoformat(), "payment_method": "on_site", **extra}


async def test_availability_and_on_site_booking(client: AsyncClient):
    venue = await setup_venue(client)
    player = await register(client, phone="+30 690 0000000")
    day = next_weekday_date()
    fid = venue["field"]["id"]

    avail = (await client.get(f"{API}/fields/{fid}/availability", params={"date": day.isoformat()})).json()
    assert len(avail["slots"]) == 15 and all(s["status"] == "available" for s in avail["slots"])

    start = local_dt(day, 20)
    resp = await client.post(f"{API}/bookings", headers=player["headers"], json=_booking(fid, start, slot_count=2))
    assert resp.status_code == 201, resp.text
    booking = resp.json()["booking"]
    assert booking["status"] == "confirmed"
    assert booking["price_cents"] == 8000  # 2 slots, computed on the server
    assert booking["company"]["phone"] == "+30 210 1234567"
    assert booking["customer"]["phone"] == "+30 690 0000000"
    assert resp.json()["payment"] is None

    avail = (await client.get(f"{API}/fields/{fid}/availability", params={"date": day.isoformat()})).json()
    statuses = {s["local_start"][:5]: s["status"] for s in avail["slots"]}
    assert statuses["20:00"] == statuses["21:00"] == "booked" and statuses["19:00"] == "available"

    cal = (
        await client.get(f"{API}/fields/{fid}/availability/calendar", params={"start": day.isoformat(), "days": 3})
    ).json()
    assert cal[0]["available"] == 13 and cal[1]["available"] == 15


async def test_client_cannot_set_price_or_status(client: AsyncClient):
    venue = await setup_venue(client)
    player = await register(client)
    start = local_dt(next_weekday_date(), 18)
    for extra in ({"price_cents": 1}, {"status": "confirmed"}, {"payment_status": "paid"}, {"user_id": "x"}):
        resp = await client.post(
            f"{API}/bookings", headers=player["headers"], json=_booking(venue["field"]["id"], start, **extra)
        )
        assert resp.status_code == 422


async def test_only_offered_slots_can_be_booked(client: AsyncClient):
    venue = await setup_venue(client)
    player = await register(client)
    fid = venue["field"]["id"]
    day = next_weekday_date()
    cases = [
        local_dt(day, 18, 30),  # not a slot boundary
        local_dt(day, 5),  # outside opening hours
        local_dt(day, 22),  # 22:00 exists but 2 slots would run past closing
    ]
    for i, start in enumerate(cases):
        payload = _booking(fid, start, slot_count=2 if i == 2 else 1)
        resp = await client.post(f"{API}/bookings", headers=player["headers"], json=payload)
        assert resp.status_code == 422, (start, resp.text)
        assert resp.json()["error"]["code"] == "slot_not_offered"

    past = datetime.now(TZ).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    resp = await client.post(f"{API}/bookings", headers=player["headers"], json=_booking(fid, past))
    assert resp.status_code == 422

    far = local_dt(day + timedelta(days=200), 18)
    resp = await client.post(f"{API}/bookings", headers=player["headers"], json=_booking(fid, far))
    assert resp.status_code == 422


async def test_double_booking_is_impossible_even_concurrently(client: AsyncClient):
    venue = await setup_venue(client)
    players = [await register(client) for _ in range(5)]
    start = local_dt(next_weekday_date(), 19)
    results = await asyncio.gather(
        *[
            client.post(f"{API}/bookings", headers=p["headers"], json=_booking(venue["field"]["id"], start))
            for p in players
        ]
    )
    codes = sorted(r.status_code for r in results)
    assert codes == [201, 409, 409, 409, 409], codes


async def test_overlapping_multi_slot_booking_conflicts(client: AsyncClient):
    venue = await setup_venue(client)
    a, b = await register(client), await register(client)
    day = next_weekday_date()
    fid = venue["field"]["id"]
    assert (
        await client.post(f"{API}/bookings", headers=a["headers"], json=_booking(fid, local_dt(day, 19)))
    ).status_code == 201
    resp = await client.post(
        f"{API}/bookings", headers=b["headers"], json=_booking(fid, local_dt(day, 18), slot_count=2)
    )
    assert resp.status_code == 409


async def test_idempotency_key_returns_same_booking(client: AsyncClient):
    venue = await setup_venue(client)
    player = await register(client)
    headers = {**player["headers"], "Idempotency-Key": "abc12345-retry"}
    payload = _booking(venue["field"]["id"], local_dt(next_weekday_date(), 18))
    first = await client.post(f"{API}/bookings", headers=headers, json=payload)
    second = await client.post(f"{API}/bookings", headers=headers, json=payload)
    assert first.status_code == second.status_code == 201
    assert first.json()["booking"]["id"] == second.json()["booking"]["id"]


async def test_players_only_see_their_own_bookings(client: AsyncClient):
    venue = await setup_venue(client)
    alice, mallory = await register(client), await register(client)
    resp = await client.post(
        f"{API}/bookings",
        headers=alice["headers"],
        json=_booking(venue["field"]["id"], local_dt(next_weekday_date(), 18)),
    )
    bid = resp.json()["booking"]["id"]
    assert (await client.get(f"{API}/bookings/{bid}", headers=mallory["headers"])).status_code == 404
    assert (await client.post(f"{API}/bookings/{bid}/cancel", headers=mallory["headers"], json={})).status_code == 404
    assert (await client.get(f"{API}/owner/bookings/{bid}", headers=mallory["headers"])).status_code == 403
    assert (await client.get(f"{API}/bookings", headers=mallory["headers"])).json()["total"] == 0
    assert (await client.get(f"{API}/bookings", headers=alice["headers"])).json()["total"] == 1
    assert (await client.get(f"{API}/bookings/{bid}")).status_code == 401


async def test_player_cancellation_policy(client: AsyncClient):
    venue = await setup_venue(client)
    player = await register(client)
    fid = venue["field"]["id"]
    far = await client.post(
        f"{API}/bookings", headers=player["headers"], json=_booking(fid, local_dt(next_weekday_date(3), 18))
    )
    resp = await client.post(
        f"{API}/bookings/{far.json()['booking']['id']}/cancel", headers=player["headers"], json={"reason": "Rain"}
    )
    assert resp.status_code == 200 and resp.json()["status"] == "cancelled"

    # Inside the 24h window: not cancellable by the player
    soon_start = (datetime.now(TZ) + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
    if 8 <= soon_start.hour <= 22:
        soon = await client.post(f"{API}/bookings", headers=player["headers"], json=_booking(fid, soon_start))
        assert soon.status_code == 201, soon.text
        assert soon.json()["booking"]["can_cancel"] is False
        resp = await client.post(
            f"{API}/bookings/{soon.json()['booking']['id']}/cancel", headers=player["headers"], json={}
        )
        assert resp.status_code == 409


async def test_owner_views_creates_and_cancels_bookings(client: AsyncClient):
    venue = await setup_venue(client)
    player = await register(client)
    day = next_weekday_date()
    fid, cid, h = venue["field"]["id"], venue["company"]["id"], venue["h"]

    await client.post(f"{API}/bookings", headers=player["headers"], json=_booking(fid, local_dt(day, 18)))
    manual = await client.post(
        f"{API}/owner/fields/{fid}/bookings",
        headers=h,
        json={
            "start_at": local_dt(day, 19).isoformat(),
            "customer_name": "Phone customer",
            "customer_phone": "+30 691 1111111",
        },
    )
    assert manual.status_code == 201, manual.text
    assert manual.json()["created_by_company"] is True

    listing = await client.get(
        f"{API}/owner/companies/{cid}/bookings",
        headers=h,
        params={"date_from": day.isoformat(), "date_to": day.isoformat()},
    )
    assert [b["customer"]["name"] for b in listing.json()] == ["Test User", "Phone customer"]

    player_booking = listing.json()[0]["id"]
    assert (await client.post(f"{API}/owner/bookings/{player_booking}/cancel", headers=h, json={})).status_code == 422
    resp = await client.post(f"{API}/owner/bookings/{player_booking}/cancel", headers=h, json={"reason": "Maintenance"})
    assert resp.status_code == 200 and resp.json()["cancelled_by"] == "company"

    paid = await client.post(f"{API}/owner/bookings/{manual.json()['id']}/paid", headers=h)
    assert paid.json()["payment_status"] == "paid"

    dash = (await client.get(f"{API}/owner/companies/{cid}/dashboard", headers=h)).json()
    assert dash["upcoming_week"] == 1 and dash["occupancy_week_percent"] > 0


async def test_owner_cannot_book_own_field_as_player(client: AsyncClient):
    venue = await setup_venue(client)
    resp = await client.post(
        f"{API}/bookings", headers=venue["h"], json=_booking(venue["field"]["id"], local_dt(next_weekday_date(), 18))
    )
    assert resp.status_code == 403


async def test_closed_day_has_no_slots(client: AsyncClient):
    venue = await setup_venue(client)
    day = next_weekday_date(4)
    resp = await client.post(
        f"{API}/owner/fields/{venue['field']['id']}/exceptions",
        headers=venue["h"],
        json={"date": day.isoformat(), "is_closed": True, "note": "Tournament"},
    )
    assert resp.status_code == 201
    avail = (
        await client.get(f"{API}/fields/{venue['field']['id']}/availability", params={"date": day.isoformat()})
    ).json()
    assert avail["closed"] is True and avail["slots"] == [] and avail["note"] == "Tournament"


async def test_online_payment_requires_connected_company(client: AsyncClient):
    venue = await setup_venue(client, online=True)
    player = await register(client)
    payload = {**_booking(venue["field"]["id"], local_dt(next_weekday_date(), 18)), "payment_method": "online"}
    resp = await client.post(f"{API}/bookings", headers=player["headers"], json=payload)
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "payment_method_unavailable"


async def test_owner_sees_availability_of_hidden_field(client: AsyncClient):
    venue = await setup_venue(client)
    fid = venue["field"]["id"]
    day = next_weekday_date().isoformat()
    resp = await client.patch(f"{API}/owner/fields/{fid}", headers=venue["h"], json={"is_active": False})
    assert resp.status_code == 200
    assert (await client.get(f"{API}/fields/{fid}/availability", params={"date": day})).status_code == 404
    owner_view = await client.get(f"{API}/owner/fields/{fid}/availability", params={"date": day}, headers=venue["h"])
    assert owner_view.status_code == 200 and len(owner_view.json()["slots"]) == 15
    stranger = await register(client, account_type="owner", phone="+30 690 1111111")
    other = await client.get(
        f"{API}/owner/fields/{fid}/availability", params={"date": day}, headers=stranger["headers"]
    )
    assert other.status_code == 404
