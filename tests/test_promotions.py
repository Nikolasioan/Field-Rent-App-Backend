"""Promotions: automatic deals and discount codes, the price the server works out, the limits, the
wall against guessing codes, the deal announcement and the results on the owner dashboard."""

import uuid
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select, update

from app.core.database import SessionFactory
from app.modules.notifications.models import Notification
from app.modules.promotions.announcements import announce_new_deals, describe_days
from app.modules.promotions.models import Promotion
from app.modules.promotions.rules import PricedSlot, booking_discount
from tests.conftest import API, TZ, local_dt, next_weekday_date, register, setup_venue
from tests.test_manual_bookings import manual, move_to

DAY = next_weekday_date(3)


def today() -> date:
    return datetime.now(TZ).date()


def deal(**extra: Any) -> dict[str, Any]:
    return {
        "kind": "deal",
        "name": "Quiet afternoons",
        "discount_type": "percent",
        "discount_value": 20,
        "starts_on": today().isoformat(),
        "start_time": "14:00",
        "end_time": "17:00",
        **extra,
    }


def code(value: str = "SUMMER10", **extra: Any) -> dict[str, Any]:
    return {
        "kind": "code",
        "name": "Summer",
        "code": value,
        "discount_type": "percent",
        "discount_value": 10,
        "starts_on": today().isoformat(),
        **extra,
    }


async def create(client: AsyncClient, venue: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    resp = await client.post(
        f"{API}/owner/companies/{venue['company']['id']}/promotions", headers=venue["h"], json=body
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def book(client: AsyncClient, player: dict[str, Any], venue: dict[str, Any], hour: int, **extra: Any) -> Any:
    return await client.post(
        f"{API}/bookings",
        headers=player["headers"],
        json={
            "field_id": venue["field"]["id"],
            "start_at": local_dt(DAY, hour).isoformat(),
            "payment_method": "on_site",
            **extra,
        },
    )


async def quote(client: AsyncClient, player: dict[str, Any], venue: dict[str, Any], hour: int, **extra: Any) -> Any:
    return await client.post(
        f"{API}/bookings/quote",
        headers=player["headers"],
        json={"field_id": venue["field"]["id"], "start_at": local_dt(DAY, hour).isoformat(), **extra},
    )


# --- Pricing rules --------------------------------------------------------------------------------


def test_amount_codes_take_off_once_and_deals_per_slot() -> None:
    p: Any = SimpleNamespace(
        kind="code",
        starts_on=date(2026, 1, 1),
        ends_on=None,
        weekdays=None,
        start_time=None,
        end_time=None,
        field_ids=None,
        min_minutes=None,
        discount_type="amount",
        discount_value=500,
    )
    day = date(2026, 3, 2)
    slots = [
        PricedSlot(local_dt(day, 10), local_dt(day, 11), 4000),
        PricedSlot(local_dt(day, 11), local_dt(day, 12), 300),
    ]
    field = uuid.uuid4()
    assert booking_discount(p, field, slots, TZ) == 500  # once for the booking
    p.kind = "deal"
    assert booking_discount(p, field, slots, TZ) == 800  # per slot, never below zero: 500 + 300
    p.min_minutes = 180
    assert booking_discount(p, field, slots, TZ) == 0


def test_day_ranges_read_naturally() -> None:
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    assert describe_days([1, 2, 3, 4, 5], names) == "Mon–Fri"
    assert describe_days([6, 7], names) == "Sat, Sun"
    assert describe_days([1, 3, 4, 5], names) == "Mon, Wed–Fri"
    assert describe_days(None, names) == ""


# --- Deals ----------------------------------------------------------------------------------------


async def test_deal_lowers_matching_slots_and_the_server_charges_it(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    promo = await create(client, venue, deal())
    assert promo["state"] == "running" and promo["uses"] == 0

    day = await client.get(f"{API}/fields/{venue['field']['id']}/availability", params={"date": DAY.isoformat()})
    slots = {s["local_start"][:5]: s for s in day.json()["slots"]}
    assert slots["14:00"]["price_cents"] == 3200 and slots["14:00"]["original_price_cents"] == 4000
    assert slots["16:00"]["original_price_cents"] == 4000
    assert slots["17:00"]["price_cents"] == 4000 and slots["17:00"]["original_price_cents"] is None

    player = await register(client)
    q = await quote(client, player, venue, 16, slot_count=2)  # 16:00 is in the deal, 17:00 isn't
    assert q.status_code == 200, q.text
    assert q.json() | {"promotion": None} == {
        "list_price_cents": 8000,
        "discount_cents": 800,
        "price_cents": 7200,
        "currency": q.json()["currency"],
        "promotion": None,
        "code_status": None,
    }
    assert q.json()["promotion"]["name"] == "Quiet afternoons"

    resp = await book(client, player, venue, 16, slot_count=2)
    assert resp.status_code == 201, resp.text
    booking = resp.json()["booking"]
    assert booking["price_cents"] == 7200 and booking["discount_cents"] == 800
    assert booking["promotion"]["name"] == "Quiet afternoons"

    # The venue card has a Deal badge, and "Deals near you" finds it.
    found = await client.get(f"{API}/companies", params={"deals_only": True, "lat": 37.98, "lng": 23.72})
    assert [c["id"] for c in found.json()["items"]] == [venue["company"]["id"]]
    assert found.json()["items"][0]["deal"]["discount_value"] == 20
    detail = await client.get(f"{API}/companies/{venue['company']['id']}")
    assert [d["name"] for d in detail.json()["deals"]] == ["Quiet afternoons"]

    # Paused: gone for new bookings, the booking made keeps its price.
    assert (await client.post(f"{API}/owner/promotions/{promo['id']}/pause", headers=venue["h"])).status_code == 200
    assert (await quote(client, player, venue, 14)).json()["discount_cents"] == 0
    found = await client.get(f"{API}/companies", params={"deals_only": True})
    assert found.json()["items"] == []
    mine = await client.get(f"{API}/bookings/{booking['id']}", headers=player["headers"])
    assert mine.json()["price_cents"] == 7200


async def test_the_price_can_not_be_sent_by_the_app(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    player = await register(client)
    for extra in ({"price_cents": 1}, {"discount_cents": 4000}, {"promotion_id": venue["company"]["id"]}):
        resp = await book(client, player, venue, 10, **extra)
        assert resp.status_code == 422, extra


async def test_deal_for_new_customers_and_once_per_player(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    await create(client, venue, deal(start_time=None, end_time=None, new_customers_only=True))
    player = await register(client)
    assert (await book(client, player, venue, 10)).json()["booking"]["discount_cents"] == 800
    # Now a customer: no more crossed-out prices, and full price.
    day = await client.get(
        f"{API}/fields/{venue['field']['id']}/availability",
        params={"date": DAY.isoformat()},
        headers=player["headers"],
    )
    assert all(s["original_price_cents"] is None for s in day.json()["slots"])
    assert (await book(client, player, venue, 11)).json()["booking"]["discount_cents"] == 0


async def test_used_up_deal_and_cancelling_gives_the_use_back(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    promo = await create(client, venue, deal(start_time=None, end_time=None, max_uses=1))
    first, second = await register(client), await register(client)
    taken = await book(client, first, venue, 10)
    assert taken.json()["booking"]["discount_cents"] == 800
    assert (await book(client, second, venue, 11)).json()["booking"]["discount_cents"] == 0
    listed = await client.get(f"{API}/owner/companies/{venue['company']['id']}/promotions", headers=venue["h"])
    assert listed.json()[0]["state"] == "used_up" and listed.json()[0]["uses"] == 1

    cancelled = await client.post(
        f"{API}/bookings/{taken.json()['booking']['id']}/cancel", headers=first["headers"], json={}
    )
    assert cancelled.status_code == 200
    assert (await book(client, second, venue, 12)).json()["booking"]["discount_cents"] == 800
    one = await client.get(f"{API}/owner/promotions/{promo['id']}", headers=venue["h"])
    assert one.json()["promotion"]["uses"] == 1


async def test_minimum_length(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    await create(client, venue, deal(start_time=None, end_time=None, min_minutes=90))
    day = await client.get(f"{API}/fields/{venue['field']['id']}/availability", params={"date": DAY.isoformat()})
    assert day.json()["deal_min_minutes"] == 90
    assert all(s["original_price_cents"] is None for s in day.json()["slots"])
    player = await register(client)
    assert (await quote(client, player, venue, 10)).json()["discount_cents"] == 0
    assert (await quote(client, player, venue, 10, slot_count=2)).json()["discount_cents"] == 1600


# --- Codes ----------------------------------------------------------------------------------------


async def test_code_at_checkout(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    await create(client, venue, code(once_per_player=True))
    player = await register(client)

    q = await quote(client, player, venue, 10, promo_code=" summer10 ")
    assert q.status_code == 200, q.text
    assert q.json()["discount_cents"] == 400 and q.json()["code_status"] == "applied"
    resp = await book(client, player, venue, 10, promo_code="SUMMER10")
    assert resp.json()["booking"]["discount_cents"] == 400
    assert resp.json()["booking"]["promotion"]["code"] == "SUMMER10"

    again = await quote(client, player, venue, 11, promo_code="SUMMER10")
    assert again.status_code == 422 and again.json()["error"]["code"] == "code_already_used"
    wrong = await quote(client, player, venue, 11, promo_code="WINTER")
    assert wrong.status_code == 422 and wrong.json()["error"]["code"] == "code_invalid"

    # A code from another venue doesn't work here.
    other = await setup_venue(client)
    await create(client, other, code("OTHER5"))
    elsewhere = await quote(client, player, venue, 11, promo_code="OTHER5")
    assert elsewhere.json()["error"]["code"] == "code_invalid"


async def test_code_amount_and_better_deal(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    await create(client, venue, deal(start_time=None, end_time=None, discount_value=50))
    await create(client, venue, code("FIVE", discount_type="amount", discount_value=500))
    player = await register(client)
    q = await quote(client, player, venue, 10, slot_count=2, promo_code="FIVE")
    # The deal (50% of 80 = 40) beats the code (5): the deal stays, the code isn't used up.
    assert q.json()["discount_cents"] == 4000 and q.json()["code_status"] == "better_deal"
    assert q.json()["promotion"]["kind"] == "deal"


async def test_code_dates_limits_and_expiry(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    later = await create(client, venue, code("LATER", starts_on=(DAY + timedelta(days=1)).isoformat()))
    player = await register(client)
    resp = await quote(client, player, venue, 10, promo_code="LATER")
    assert resp.json()["error"]["code"] == "code_not_started"
    ended = await client.post(f"{API}/owner/promotions/{later['id']}/end", headers=venue["h"])
    assert ended.json()["state"] == "ended"
    assert (await quote(client, player, venue, 10, promo_code="LATER")).json()["error"]["code"] == "code_invalid"
    # Ended codes free the name for a new promotion.
    await create(client, venue, code("LATER"))
    taken = await client.post(
        f"{API}/owner/companies/{venue['company']['id']}/promotions", headers=venue["h"], json=code("LATER")
    )
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "code_taken"


async def test_guessing_codes_hits_a_wall(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    await create(client, venue, code("RIGHT1"))
    player = await register(client)
    for i in range(10):
        assert (await quote(client, player, venue, 10, promo_code=f"WRONG{i}")).status_code == 422
    # Even the right code is refused now: a script can't tell a hit from a miss.
    blocked = await quote(client, player, venue, 10, promo_code="RIGHT1")
    assert blocked.status_code == 429
    assert (await book(client, player, venue, 10, promo_code="RIGHT1")).status_code == 429
    # Booking without a code still works.
    assert (await book(client, player, venue, 10)).status_code == 201


# --- Owner side -----------------------------------------------------------------------------------


async def test_only_the_owner_manages_promotions(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    promo = await create(client, venue, code())
    stranger = await setup_venue(client)
    sh = stranger["h"]
    assert (await client.get(f"{API}/owner/promotions/{promo['id']}", headers=sh)).status_code == 404
    assert (await client.post(f"{API}/owner/promotions/{promo['id']}/end", headers=sh)).status_code == 404
    assert (await client.put(f"{API}/owner/promotions/{promo['id']}", headers=sh, json=code())).status_code == 404
    assert (await client.delete(f"{API}/owner/promotions/{promo['id']}", headers=sh)).status_code == 404
    cid = venue["company"]["id"]
    assert (await client.get(f"{API}/owner/companies/{cid}/promotions", headers=sh)).status_code == 404
    assert (await client.post(f"{API}/owner/companies/{cid}/promotions", headers=sh, json=code())).status_code == 404
    # A field of another venue can't be targeted.
    wrong_field = deal(field_ids=[stranger["field"]["id"]])
    resp = await client.post(f"{API}/owner/companies/{cid}/promotions", headers=venue["h"], json=wrong_field)
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "invalid_fields"
    player = await register(client)
    assert (await client.get(f"{API}/owner/companies/{cid}/promotions", headers=player["headers"])).status_code == 403


async def test_validation(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    url = f"{API}/owner/companies/{venue['company']['id']}/promotions"
    for body in (
        deal(discount_value=150),
        code(code="no spaces!"),
        deal(start_time="17:00", end_time="14:00"),
        deal(start_time="14:00", end_time=None),
        {**code(), "code": None},
        deal(starts_on=(today() - timedelta(days=1)).isoformat()),
        deal(ends_on=(today() - timedelta(days=1)).isoformat()),
        {**deal(), "uses": 5},
    ):
        assert (await client.post(url, headers=venue["h"], json=body)).status_code == 422, body


async def test_used_promotions_are_ended_not_deleted(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    unused = await create(client, venue, code("UNUSED"))
    assert (await client.delete(f"{API}/owner/promotions/{unused['id']}", headers=venue["h"])).status_code == 204
    used = await create(client, venue, code("USED"))
    player = await register(client)
    assert (await book(client, player, venue, 10, promo_code="USED")).status_code == 201
    resp = await client.delete(f"{API}/owner/promotions/{used['id']}", headers=venue["h"])
    assert resp.status_code == 409
    renamed = await client.put(f"{API}/owner/promotions/{used['id']}", headers=venue["h"], json=code("NEWNAME"))
    assert renamed.status_code == 409 and renamed.json()["error"]["code"] == "code_in_use"
    better = await client.put(
        f"{API}/owner/promotions/{used['id']}", headers=venue["h"], json=code("USED", discount_value=15)
    )
    assert better.status_code == 200 and better.json()["discount_value"] == 15


# --- Announcement ---------------------------------------------------------------------------------


async def test_new_deal_is_announced_once_to_nearby_players(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    regular = await register(client)
    assert (await book(client, regular, venue, 9)).status_code == 201
    other_sport = await register(client)  # never played football: not told

    await create(client, venue, deal())
    await announce_new_deals()
    await create(client, venue, deal(name="Second deal"))
    await announce_new_deals()

    async with SessionFactory() as session:
        rows = (await session.execute(select(Notification.user_id, Notification.data))).all()
    deals = [(u, d) for u, d in rows if d.get("promotion_id")]
    assert [str(u) for u, _ in deals] == [regular["user"]["id"]]  # once a week per venue
    assert deals[0][1]["when_en"] == "14:00–17:00"
    assert other_sport["user"]["id"] not in {str(u) for u, _ in deals}

    # Players can turn deals off.
    settings = await client.get(f"{API}/me/notification-settings", headers=regular["headers"])
    assert "deals" in {c["category"] for c in settings.json()["categories"]}


# --- Results --------------------------------------------------------------------------------------


async def test_results_compare_the_deal_hours_with_before(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    fid, h = venue["field"]["id"], venue["h"]
    promo = await create(client, venue, deal())
    started = today() - timedelta(days=14)
    async with SessionFactory() as session, session.begin():
        await session.execute(update(Promotion).where(Promotion.id == promo["id"]).values(starts_on=started))

    # Before: one phone booking at 15:00 by a regular, and one at 19:00 (other hours).
    before_day = started - timedelta(days=5)
    for hour, name, phone in ((15, "Regular", "6900000001"), (19, "Evening", "6900000002")):
        resp = await client.post(
            f"{API}/owner/fields/{fid}/bookings",
            headers=h,
            json=manual(local_dt(DAY, hour), customer_name=name, customer_phone=phone),
        )
        await move_to(resp.json()["id"], before_day, hour)

    # During: three new players use the deal; one comes back later at full price.
    during_day = started + timedelta(days=3)
    players = [await register(client) for _ in range(3)]
    for i, player in enumerate(players):
        resp = await book(client, player, venue, 14 + i)
        assert resp.json()["booking"]["discount_cents"] == 800
        await move_to(resp.json()["booking"]["id"], during_day, 14 + i)
    back = await book(client, players[0], venue, 20)
    assert back.json()["booking"]["discount_cents"] == 0

    result = (await client.get(f"{API}/owner/promotions/{promo['id']}", headers=h)).json()
    assert result["bookings"] == 3 and result["discount_cents"] == 2400 and result["revenue_cents"] == 9600
    assert result["customers"] == {
        "customers": 3,
        "new": 3,
        "returning": 0,
        "came_back": 1,
        "came_back_bookings": 1,
        "came_back_revenue_cents": 4000,
    }
    hours = result["hours"]
    assert hours["has_before"] is True
    assert hours["bookings_before"] == 1 and hours["bookings_during"] == 3
    assert hours["revenue_before_cents"] == 4000 and hours["revenue_during_cents"] == 9600
    assert hours["extra_revenue_cents"] == 5600
    assert hours["occupancy_during_percent"] > hours["occupancy_before_percent"] > 0
    assert hours["other_occupancy_before_percent"] > 0
    assert result["verdict"] == "paying_off"

    listed = await client.get(f"{API}/owner/companies/{venue['company']['id']}/promotions/results", headers=h)
    assert [r["promotion"]["id"] for r in listed.json()] == [promo["id"]]
    stranger = await setup_venue(client)
    assert (await client.get(f"{API}/owner/promotions/{promo['id']}", headers=stranger["h"])).status_code == 404
