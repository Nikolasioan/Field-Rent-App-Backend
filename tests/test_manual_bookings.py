"""Bookings the venue enters itself: phone and walk-in, weekly regulars, no-shows, customer lookup."""

from datetime import date, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import update

from app.core.database import SessionFactory
from app.modules.bookings.models import Booking
from tests.conftest import API, local_dt, mailbox, next_weekday_date, pushes, register, setup_venue
from tests.conftest import last_email as _last_email


async def move_to(booking_id: str, day: date, hour: int) -> None:
    """Put a booking in the past (bookings can't be made there through the API)."""
    async with SessionFactory() as session, session.begin():
        await session.execute(
            update(Booking)
            .where(Booking.id == booking_id)
            .values(start_at=local_dt(day, hour), end_at=local_dt(day, hour + 1))
        )


def manual(start: Any, **extra: Any) -> dict[str, Any]:
    return {"start_at": start.isoformat(), "customer_name": "Nikos Papas", "customer_phone": "6911111111", **extra}


async def test_phone_booking_with_agreed_price_and_confirmation_email(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    fid, h = venue["field"]["id"], venue["h"]
    day = next_weekday_date()
    resp = await client.post(
        f"{API}/owner/fields/{fid}/bookings",
        headers=h,
        json=manual(
            local_dt(day, 19),
            slot_count=2,
            source="walk_in",
            price_cents=7000,
            customer_email="nikos@example.com",
            send_confirmation=True,
        ),
    )
    assert resp.status_code == 201, resp.text
    booking = resp.json()
    assert booking["price_cents"] == 7000  # the agreed price, not 2 x 40
    assert booking["source"] == "walk_in" and booking["created_by_company"] is True
    assert booking["customer"]["email"] == "nikos@example.com"
    assert booking["series_id"] is None and booking["no_show"] is False and booking["can_mark_no_show"] is False
    email = await _last_email("nikos@example.com")
    assert "Arena Sports" in email.text and "pay at the venue" in email.text
    assert not [m for m in mailbox().outbox if m.to == venue["owner"]["email"] and "New booking" in m.subject]
    assert not pushes().sent  # the venue entered it itself

    # The slot is now taken for players too
    player = await register(client)
    taken = await client.post(
        f"{API}/bookings",
        headers=player["headers"],
        json={"field_id": fid, "start_at": local_dt(day, 20).isoformat(), "payment_method": "on_site"},
    )
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "slot_taken"
    slots = (await client.get(f"{API}/fields/{fid}/availability", params={"date": day.isoformat()})).json()["slots"]
    assert [s["status"] for s in slots if s["local_start"] in ("19:00:00", "20:00:00")] == ["booked", "booked"]


async def test_manual_booking_input_is_validated(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    url = f"{API}/owner/fields/{venue['field']['id']}/bookings"
    start = local_dt(next_weekday_date(), 18)
    for bad in (
        manual(start, source="app"),  # only the app itself makes app bookings
        manual(start, send_confirmation=True),  # no email to send it to
        manual(start, price_cents=-1),
        manual(start, user_id="00000000-0000-0000-0000-000000000000"),  # unknown fields are rejected
        manual(start, status="cancelled"),
        manual(start, customer_email="not-an-email"),
    ):
        resp = await client.post(url, headers=venue["h"], json=bad)
        assert resp.status_code == 422, bad
    # A time the field doesn't offer
    resp = await client.post(url, headers=venue["h"], json=manual(local_dt(next_weekday_date(), 18, 30)))
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "slot_not_offered"


async def test_only_the_owner_can_book_their_fields(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    other = await setup_venue(client)
    player = await register(client)
    url = f"{API}/owner/fields/{venue['field']['id']}/bookings"
    body = manual(local_dt(next_weekday_date(), 18))
    assert (await client.post(url, headers=other["h"], json=body)).status_code == 404
    assert (await client.post(url, headers=player["headers"], json=body)).status_code == 403
    assert (await client.post(url, json=body)).status_code == 401
    series = {**body, "weeks": 3}
    for path in ("series", "series/preview"):
        assert (await client.post(f"{url}/{path}", headers=other["h"], json=series)).status_code == 404


async def test_weekly_series_preview_create_and_cancel_the_rest(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    fid, h = venue["field"]["id"], venue["h"]
    day = next_weekday_date(3)
    # Week 2 is taken by a player, week 3 is a closed day
    player = await register(client)
    resp = await client.post(
        f"{API}/bookings",
        headers=player["headers"],
        json={
            "field_id": fid,
            "start_at": local_dt(day + timedelta(weeks=1), 20).isoformat(),
            "payment_method": "on_site",
        },
    )
    assert resp.status_code == 201
    resp = await client.post(
        f"{API}/owner/fields/{fid}/exceptions",
        headers=h,
        json={"date": (day + timedelta(weeks=2)).isoformat(), "is_closed": True},
    )
    assert resp.status_code == 201

    body = manual(local_dt(day, 20), weeks=5, customer_email="team@example.com", send_confirmation=True)
    preview = await client.post(f"{API}/owner/fields/{fid}/bookings/series/preview", headers=h, json=body)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert [o["problem"] for o in data["occurrences"]] == [None, "taken", "not_offered", None, None]
    assert data["available"] == 3 and data["total_cents"] == 3 * 4000

    refused = await client.post(f"{API}/owner/fields/{fid}/bookings/series", headers=h, json=body)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "series_unavailable"

    created = await client.post(
        f"{API}/owner/fields/{fid}/bookings/series", headers=h, json={**body, "skip_unavailable": True}
    )
    assert created.status_code == 201, created.text
    bookings = created.json()["bookings"]
    assert len(bookings) == 3 and len(created.json()["skipped"]) == 2
    assert len({b["series_id"] for b in bookings}) == 1
    assert [b["series_remaining"] for b in bookings] == [2, 1, 0]
    assert "3 weeks" in (await _last_email("team@example.com")).text  # one email for the whole series

    # Cancel the second week and everything after it
    mailbox().outbox.clear()
    resp = await client.post(
        f"{API}/owner/bookings/{bookings[1]['id']}/cancel",
        headers=h,
        json={"reason": "Team stopped", "scope": "following"},
    )
    assert resp.status_code == 200 and resp.json()["status"] == "cancelled"
    first = (await client.get(f"{API}/owner/bookings/{bookings[0]['id']}", headers=h)).json()
    last = (await client.get(f"{API}/owner/bookings/{bookings[2]['id']}", headers=h)).json()
    assert first["status"] == "confirmed" and first["series_remaining"] == 0
    assert last["status"] == "cancelled"
    assert len([m for m in mailbox().outbox if m.to == "team@example.com"]) == 1


async def test_no_shows_payments_and_editing(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    fid, cid, h = venue["field"]["id"], venue["company"]["id"], venue["h"]
    day = next_weekday_date()
    walk_in = (
        await client.post(f"{API}/owner/fields/{fid}/bookings", headers=h, json=manual(local_dt(day, 18)))
    ).json()
    url = f"{API}/owner/bookings/{walk_in['id']}"

    early = await client.post(f"{url}/no-show", headers=h)
    assert early.status_code == 409 and early.json()["error"]["code"] == "not_started"

    yesterday = next_weekday_date(-1)
    await move_to(walk_in["id"], yesterday, 18)
    unpaid = (await client.get(f"{API}/owner/companies/{cid}/bookings/unpaid", headers=h)).json()
    assert [b["id"] for b in unpaid] == [walk_in["id"]]

    marked = await client.post(f"{url}/no-show", headers=h)
    assert marked.status_code == 200 and marked.json()["no_show"] is True
    assert (await client.get(f"{API}/owner/companies/{cid}/bookings/unpaid", headers=h)).json() == []
    assert (await client.delete(f"{url}/no-show", headers=h)).json()["no_show"] is False

    # Customer details and price of a manual booking can be corrected
    edited = await client.patch(url, headers=h, json={"customer_name": "Nikos P.", "price_cents": 3500})
    assert edited.status_code == 200 and edited.json()["customer"]["name"] == "Nikos P."
    assert edited.json()["price_cents"] == 3500
    assert (await client.patch(url, headers=h, json={"customer_name": None})).status_code == 422
    await client.post(f"{url}/paid", headers=h)
    same = await client.patch(url, headers=h, json={"price_cents": 3500, "customer_phone": None})
    assert same.status_code == 200 and same.json()["customer"]["phone"] is None  # unchanged price is fine
    paid_edit = await client.patch(url, headers=h, json={"price_cents": 1})
    assert paid_edit.status_code == 409 and paid_edit.json()["error"]["code"] == "already_paid"

    # ...but a player's booking keeps what the player gave
    player = await register(client)
    resp = await client.post(
        f"{API}/bookings",
        headers=player["headers"],
        json={"field_id": fid, "start_at": local_dt(day, 21).isoformat(), "payment_method": "on_site"},
    )
    app_url = f"{API}/owner/bookings/{resp.json()['booking']['id']}"
    refused = await client.patch(app_url, headers=h, json={"price_cents": 0})
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "app_booking"
    assert (await client.patch(app_url, headers=h, json={"internal_notes": "Regular"})).status_code == 200

    # Nobody else can touch them
    other = await setup_venue(client)
    assert (await client.post(f"{url}/no-show", headers=other["h"])).status_code == 404
    assert (await client.patch(url, headers=other["h"], json={"price_cents": 0})).status_code == 404
    assert (await client.get(f"{API}/owner/companies/{cid}/bookings/unpaid", headers=other["h"])).status_code == 404


async def test_customer_lookup(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    fid, cid, h = venue["field"]["id"], venue["company"]["id"], venue["h"]
    day = next_weekday_date()
    for hour, name, phone in (
        (18, "Nikos Papas", "6911111111"),
        (19, "Nikos Papas", "+30 691 1111111"),
        (20, "Maria K", None),
    ):
        body = {**manual(local_dt(day, hour)), "customer_name": name, "customer_phone": phone}
        assert (await client.post(f"{API}/owner/fields/{fid}/bookings", headers=h, json=body)).status_code == 201

    url = f"{API}/owner/companies/{cid}/customers"
    found = (await client.get(url, headers=h, params={"q": "nik"})).json()
    assert len(found) == 1 and found[0]["bookings"] == 2  # same phone, written two ways
    assert (await client.get(url, headers=h, params={"q": "111 11"})).json()[0]["name"] == "Nikos Papas"
    assert (await client.get(url, headers=h, params={"q": "%%"})).json() == []  # wildcards are literal
    assert (await client.get(url, headers=h, params={"q": "a"})).status_code == 422
    other = await setup_venue(client)
    assert (await client.get(url, headers=other["h"], params={"q": "nik"})).status_code == 404


async def test_a_no_show_can_not_review_the_venue(client: AsyncClient) -> None:
    from app.core.time import utcnow

    venue = await setup_venue(client)
    player = await register(client)
    resp = await client.post(
        f"{API}/bookings",
        headers=player["headers"],
        json={
            "field_id": venue["field"]["id"],
            "start_at": local_dt(next_weekday_date(), 18).isoformat(),
            "payment_method": "on_site",
        },
    )
    booking_id = resp.json()["booking"]["id"]
    async with SessionFactory() as session, session.begin():  # the game was yesterday
        await session.execute(
            update(Booking).values(start_at=utcnow() - timedelta(days=1), end_at=utcnow() - timedelta(hours=23))
        )
    assert (await client.post(f"{API}/owner/bookings/{booking_id}/no-show", headers=venue["h"])).status_code == 200

    mine = (await client.get(f"{API}/bookings/{booking_id}", headers=player["headers"])).json()
    assert mine["can_review"] is False
    url = f"{API}/companies/{venue['company']['id']}/reviews"
    assert (await client.get(f"{url}/summary", headers=player["headers"])).json()["can_review"] is False
    resp = await client.put(f"{url}/mine", headers=player["headers"], json={"rating": 1})
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "review_requires_booking"

    # The venue takes the no-show back: they did play.
    assert (await client.delete(f"{API}/owner/bookings/{booking_id}/no-show", headers=venue["h"])).status_code == 200
    assert (await client.put(f"{url}/mine", headers=player["headers"], json={"rating": 5})).status_code == 200
