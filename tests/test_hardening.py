"""Requests a tampered app or a script could send: they must be refused cleanly (4xx), never crash
the server (5xx) or slip text into places it doesn't belong (email headers, notification titles)."""

import asyncio

from httpx import AsyncClient

from tests.conftest import API, local_dt, next_weekday_date, register, setup_venue


def _code(resp) -> str:  # type: ignore[no-untyped-def]
    return resp.json()["error"]["code"]


async def test_far_off_dates_are_rejected_not_crashing(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    h, fid, cid = venue["h"], venue["field"]["id"], venue["company"]["id"]
    player = await register(client)
    year_9999 = "9999-12-31T23:00:00+00:00"

    requests = [
        client.get(f"{API}/fields/{fid}/availability/calendar", params={"start": "9999-12-30"}),
        client.get(f"{API}/fields/{fid}/availability/calendar", params={"start": "0001-01-01"}),
        client.get(f"{API}/fields/{fid}/availability", params={"date": "9999-12-31"}),
        client.post(
            f"{API}/bookings",
            headers=player["headers"],
            json={"field_id": fid, "start_at": year_9999, "payment_method": "on_site"},
        ),
        client.post(f"{API}/bookings/quote", headers=player["headers"], json={"field_id": fid, "start_at": year_9999}),
        client.post(
            f"{API}/owner/fields/{fid}/bookings", headers=h, json={"start_at": year_9999, "customer_name": "A"}
        ),
        client.post(
            f"{API}/owner/fields/{fid}/bookings/series/preview",
            headers=h,
            json={"start_at": year_9999, "customer_name": "A", "weeks": 26},
        ),
        client.post(f"{API}/owner/fields/{fid}/exceptions", headers=h, json={"date": "9999-12-31", "is_closed": True}),
        client.get(f"{API}/owner/companies/{cid}/insights", params={"date": "9999-12-31"}, headers=h),
    ]
    for resp in await asyncio.gather(*requests):
        assert resp.status_code == 422, (resp.request.url, resp.text)


async def test_owner_bookings_range_is_validated(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    url = f"{API}/owner/companies/{venue['company']['id']}/bookings"
    for params in (
        {"date_from": "2026-01-01", "date_to": "2026-12-31"},  # longer than 62 days
        {"date_from": "2026-02-01", "date_to": "2026-01-01"},  # backwards
        {"date_from": "2026-01-01", "date_to": "0"},
        {"date_from": "2026-01-01", "date_to": "2026-01-02", "unknown": "1"},
    ):
        resp = await client.get(url, headers=venue["h"], params=params)
        assert resp.status_code == 422, (params, resp.text)
    ok = await client.get(url, headers=venue["h"], params={"date_from": "2026-01-01", "date_to": "2026-01-31"})
    assert ok.status_code == 200


async def test_owner_bookings_stop_a_year_ahead(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    url = f"{API}/owner/fields/{venue['field']['id']}/bookings"
    far = next_weekday_date(400)
    resp = await client.post(
        url, headers=venue["h"], json={"start_at": local_dt(far, 18).isoformat(), "customer_name": "A"}
    )
    assert resp.status_code == 422 and _code(resp) == "date_out_of_range"
    # Further ahead than players may book is fine: regular teams book months ahead.
    later = next_weekday_date(200)
    resp = await client.post(
        url, headers=venue["h"], json={"start_at": local_dt(later, 18).isoformat(), "customer_name": "A"}
    )
    assert resp.status_code == 201, resp.text


async def test_control_characters_are_rejected(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    h, cid = venue["h"], venue["company"]["id"]
    player = await register(client)

    # NUL anywhere in a body (PostgreSQL can't store it), even deep inside nested data.
    resp = await client.post(
        f"{API}/leagues",
        headers=player["headers"],
        json={"name": "Cup\u0000", "sport": "football", "format": "custom", "timezone": "Europe/Athens"},
    )
    assert resp.status_code == 422
    resp = await client.post(
        f"{API}/leagues",
        headers=player["headers"],
        json={
            "name": "Cup",
            "sport": "football",
            "format": "custom",
            "timezone": "Europe/Athens",
            "settings": {"note\u0000": "x"},
        },
    )
    assert resp.status_code == 422

    # Names go into email subjects and notification titles: one line only.
    for name in ("Arena\nBcc: victim@example.com", "Are\rna", "Arena\u2028Two"):
        resp = await client.patch(f"{API}/owner/companies/{cid}", headers=h, json={"name": name})
        assert resp.status_code == 422, name
    resp = await client.patch(f"{API}/me", headers=player["headers"], json={"full_name": "Maria\nK"})
    assert resp.status_code == 422

    # Free text keeps its line breaks.
    resp = await client.patch(f"{API}/owner/companies/{cid}", headers=h, json={"description": "Line one\nLine two"})
    assert resp.status_code == 200 and resp.json()["description"] == "Line one\nLine two"

    # Query strings too.
    assert (await client.get(f"{API}/companies", params={"q": "a\u0000b"})).status_code == 422
    resp = await client.get(f"{API}/owner/companies/{cid}/customers", headers=h, params={"q": "ab\u0000"})
    assert resp.status_code == 422
    assert (await client.get(f"{API}/leagues", params={"q": "\u0000"})).status_code == 422


async def test_extreme_coordinates_do_not_crash_search(client: AsyncClient) -> None:
    await setup_venue(client)
    resp = await client.get(
        f"{API}/companies",
        params={"lat": "5e-324", "lng": "144.1", "radius_km": "161.87", "min_rating": "2.2250738585072014e-308"},
    )
    assert resp.status_code == 200
    resp = await client.get(f"{API}/companies", params={"lat": "1e-320", "lng": "1e-320", "sort": "distance"})
    assert resp.status_code == 200


async def test_same_idempotency_key_at_once_makes_one_booking(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    headers = {**player["headers"], "Idempotency-Key": "double-tap-0001"}
    payload = {
        "field_id": venue["field"]["id"],
        "start_at": local_dt(next_weekday_date(), 18).isoformat(),
        "payment_method": "on_site",
    }
    results = await asyncio.gather(*[client.post(f"{API}/bookings", headers=headers, json=payload) for _ in range(4)])
    assert [r.status_code for r in results] == [201] * 4, [r.text for r in results]
    assert len({r.json()["booking"]["id"] for r in results}) == 1


async def test_booking_limits_hold_under_a_burst(client: AsyncClient) -> None:
    from app.modules.bookings.service import MAX_UPCOMING_BOOKINGS_PER_USER

    venue = await setup_venue(client)
    player = await register(client)
    day = next_weekday_date()
    tries = MAX_UPCOMING_BOOKINGS_PER_USER + 3
    results = await asyncio.gather(
        *[
            client.post(
                f"{API}/bookings",
                headers=player["headers"],
                json={
                    "field_id": venue["field"]["id"],
                    "start_at": local_dt(day, 8 + i).isoformat(),
                    "payment_method": "on_site",
                },
            )
            for i in range(tries)
        ]
    )
    created = [r for r in results if r.status_code == 201]
    assert len(created) == MAX_UPCOMING_BOOKINGS_PER_USER
    assert all(_code(r) == "limit_reached" for r in results if r.status_code != 201)


async def test_a_venue_keeps_at_least_one_way_to_pay(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    cid = venue["company"]["id"]
    resp = await client.patch(
        f"{API}/owner/companies/{cid}",
        headers=venue["h"],
        json={"allow_on_site_payment": False, "allow_online_payment": False},
    )
    assert resp.status_code == 422 and _code(resp) == "no_payment_method"
    resp = await client.patch(f"{API}/owner/companies/{cid}", headers=venue["h"], json={"allow_on_site_payment": False})
    assert resp.status_code == 422  # online payments were never switched on
    resp = await client.patch(
        f"{API}/owner/companies/{cid}",
        headers=venue["h"],
        json={"allow_on_site_payment": False, "allow_online_payment": True},
    )
    assert resp.status_code == 200


async def test_registering_the_same_push_token_twice_at_once(client: AsyncClient) -> None:
    player = await register(client)
    body = {"token": "t" * 40, "platform": "android", "timezone": "Europe/Athens"}
    results = await asyncio.gather(
        *[client.put(f"{API}/me/push-devices", headers=player["headers"], json=body) for _ in range(3)]
    )
    assert [r.status_code for r in results] == [204, 204, 204]
