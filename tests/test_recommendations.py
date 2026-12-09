from typing import Any

from httpx import AsyncClient
from sqlalchemy import func, select

from app.core.database import SessionFactory
from app.modules.fields.models import Sport
from app.modules.recommendations.models import VenueView
from app.modules.recommendations.profile import _home, _usual_hour, _weighted_median
from tests.conftest import API, local_dt, next_weekday_date, register

ATHENS = (37.98, 23.72)


async def make_venue(
    client: AsyncClient,
    name: str,
    sport: str,
    *,
    lat: float = ATHENS[0],
    lng: float = ATHENS[1],
    price: int = 4000,
    hours: tuple[str, str] = ("08:00", "23:00"),
) -> dict[str, Any]:
    owner = await register(client, "owner")
    h = owner["headers"]
    resp = await client.post(
        f"{API}/owner/companies",
        headers=h,
        json={
            "name": name,
            "phone": "+30 210 1234567",
            "address": "Main St 1",
            "city": "Athens",
            "latitude": lat,
            "longitude": lng,
        },
    )
    assert resp.status_code == 201, resp.text
    company = resp.json()
    resp = await client.post(
        f"{API}/owner/companies/{company['id']}/fields",
        headers=h,
        json={"name": "Court 1", "sport": sport, "base_price_cents": price},
    )
    assert resp.status_code == 201, resp.text
    field = resp.json()
    resp = await client.post(
        f"{API}/owner/fields/{field['id']}/rules",
        headers=h,
        json={"weekdays": [1, 2, 3, 4, 5, 6, 7], "start_time": hours[0], "end_time": hours[1], "slot_minutes": 60},
    )
    assert resp.status_code == 201, resp.text
    return {"id": company["id"], "field_id": field["id"], "owner": owner}


async def book(client: AsyncClient, player: dict[str, Any], venue: dict[str, Any], days_ahead: int, hour: int) -> None:
    start = local_dt(next_weekday_date(days_ahead), hour)
    resp = await client.post(
        f"{API}/bookings",
        headers=player["headers"],
        json={"field_id": venue["field_id"], "start_at": start.isoformat(), "payment_method": "on_site"},
    )
    assert resp.status_code == 201, resp.text


async def recommended(
    client: AsyncClient, headers: dict[str, str] | None = None, **params: Any
) -> list[dict[str, Any]]:
    resp = await client.get(f"{API}/companies", headers=headers or {}, params={"sort": "recommended", **params})
    assert resp.status_code == 200, resp.text
    return resp.json()["items"]


async def test_guests_get_a_general_ranking_without_personal_reasons(client: AsyncClient):
    await make_venue(client, "Football Arena", "football")
    await make_venue(client, "Padel Club", "padel")
    items = await recommended(client)
    assert len(items) == 2
    assert all(item["recommendation"] is None for item in items)


async def test_bookings_teach_sport_and_venue(client: AsyncClient):
    football = await make_venue(client, "Football Arena", "football")
    padel_played = await make_venue(client, "Padel Played", "padel")
    padel_new = await make_venue(client, "Padel New", "padel")
    player = await register(client)

    await book(client, player, padel_played, 2, 19)
    await book(client, player, padel_played, 3, 19)
    await book(client, player, padel_played, 4, 20)

    items = await recommended(client, player["headers"])
    order = [item["id"] for item in items]
    assert order == [padel_played["id"], padel_new["id"], football["id"]]
    assert items[0]["recommendation"] == {"reason": "played_here", "sport": None}
    assert items[1]["recommendation"]["reason"] in {"your_sport", "your_times"}

    # Someone else's habits do not change this person's list.
    other = await register(client)
    await book(client, other, football, 5, 10)
    assert [item["id"] for item in await recommended(client, player["headers"])] == order


async def test_sport_reason_is_not_repeated_when_filtering_by_that_sport(client: AsyncClient):
    played = await make_venue(client, "Padel Played", "padel")
    await make_venue(client, "Padel New", "padel", hours=("08:00", "12:00"))
    player = await register(client)
    for days in (2, 3, 4):
        await book(client, player, played, days, 19)
    items = await recommended(client, player["headers"], sport="padel")
    assert items[1]["recommendation"] is None or items[1]["recommendation"]["reason"] != "your_sport"


async def test_views_and_favorites_shape_a_new_accounts_list(client: AsyncClient):
    first = await make_venue(client, "Alpha Tennis", "tennis")
    second = await make_venue(client, "Beta Basket", "basketball")
    player = await register(client)
    general = [item["id"] for item in await recommended(client, player["headers"])]
    liked = second["id"] if general[0] == first["id"] else first["id"]

    await client.get(f"{API}/companies/{liked}", headers=player["headers"])
    resp = await client.put(f"{API}/me/favorites/{liked}", headers=player["headers"])
    assert resp.status_code == 204
    assert (await recommended(client, player["headers"]))[0]["id"] == liked


async def test_views_are_counted_once_per_visit_and_only_for_the_viewer(client: AsyncClient):
    venue = await make_venue(client, "Alpha Tennis", "tennis")
    player = await register(client)
    for _ in range(3):
        await client.get(f"{API}/companies/{venue['id']}", headers=player["headers"])
    await client.get(f"{API}/companies/{venue['id']}")  # guest
    await client.get(f"{API}/companies/{venue['id']}", headers=venue["owner"]["headers"])  # its owner
    async with SessionFactory() as session:
        rows = (await session.execute(select(VenueView.user_id, VenueView.view_count))).all()
    assert [(str(user_id), count) for user_id, count in rows] == [(player["user"]["id"], 1)]


async def test_turning_personalisation_off_forgets_and_stops_learning(client: AsyncClient):
    football = await make_venue(client, "Football Arena", "football")
    padel = await make_venue(client, "Padel Club", "padel")
    player = await register(client)
    await book(client, player, padel, 2, 19)
    await client.get(f"{API}/companies/{padel['id']}", headers=player["headers"])
    assert (await recommended(client, player["headers"]))[0]["id"] == padel["id"]

    resp = await client.patch(f"{API}/me", headers=player["headers"], json={"personalization_enabled": False})
    assert resp.status_code == 200 and resp.json()["personalization_enabled"] is False
    async with SessionFactory() as session:
        assert await session.scalar(select(func.count()).select_from(VenueView)) == 0
    await client.get(f"{API}/companies/{football['id']}", headers=player["headers"])
    async with SessionFactory() as session:
        assert await session.scalar(select(func.count()).select_from(VenueView)) == 0

    items = await recommended(client, player["headers"])
    assert all(item["recommendation"] is None for item in items)

    resp = await client.patch(f"{API}/me", headers=player["headers"], json={"personalization_enabled": None})
    assert resp.status_code == 422


async def test_live_location_favours_closer_venues(client: AsyncClient):
    near = await make_venue(client, "Near", "football", lat=37.98, lng=23.72)
    far = await make_venue(client, "Far", "football", lat=38.25, lng=21.73)  # Patras, ~180 km
    items = await recommended(client, lat=37.975, lng=23.725)
    assert [item["id"] for item in items] == [near["id"], far["id"]]
    assert items[0]["recommendation"] == {"reason": "nearby", "sport": None}
    assert items[0]["distance_km"] < 1


async def test_near_me_radius_filters_and_sorts_by_distance(client: AsyncClient):
    centre = (37.9838, 23.7275)  # Syntagma
    close = await make_venue(client, "Close", "football", lat=37.99, lng=23.73)  # under 1 km
    mid = await make_venue(client, "Mid", "football", lat=38.03, lng=23.78)  # about 7 km
    await make_venue(client, "Far", "football", lat=38.25, lng=21.73)  # about 180 km
    no_coords = await client.post(
        f"{API}/owner/companies",
        headers=close["owner"]["headers"],
        json={"name": "Unknown place", "phone": "+30 210 1234567", "address": "Main St 2", "city": "Athens"},
    )
    assert no_coords.status_code == 201

    def search(radius: float) -> Any:
        return client.get(
            f"{API}/companies", params={"lat": centre[0], "lng": centre[1], "radius_km": radius, "sort": "distance"}
        )

    page = (await search(5)).json()
    assert [item["id"] for item in page["items"]] == [close["id"]] and page["total"] == 1
    page = (await search(10)).json()
    assert [item["id"] for item in page["items"]] == [close["id"], mid["id"]]
    assert page["items"][0]["distance_km"] < page["items"][1]["distance_km"] <= 10
    assert (await search(500)).json()["total"] == 3
    assert (await search(501)).status_code == 422


def test_habit_helpers():
    assert _weighted_median([(10, 1), (20, 1), (100, 1)]) == 20
    assert _weighted_median([]) is None
    # 19:00 and 20:00 players have an evening habit; spread-out times have none.
    assert _usual_hour({19: 2, 20: 2, 10: 0.5}) in {19, 20}
    assert _usual_hour({8: 1, 12: 1, 16: 1, 20: 1, 23: 1}) is None
    # One far-away booking does not move "home".
    home = _home([(37.98, 23.72, 1), (37.99, 23.73, 1), (40.64, 22.94, 0.5)])
    assert home is not None and abs(home[0] - 37.98) < 0.02


def test_profile_top_sport():
    from app.modules.recommendations.profile import TasteProfile

    profile = TasteProfile(sports={Sport.PADEL: 0.7, Sport.TENNIS: 0.3}, confidence=1)
    assert profile.top_sport([Sport.TENNIS, Sport.PADEL]) == Sport.PADEL
    assert profile.top_sport([Sport.FOOTBALL]) is None


def test_badly_rated_venues_are_avoided_not_recommended():
    import uuid

    from app.modules.recommendations.profile import _Accumulator, _finish

    liked, disliked = uuid.uuid4(), uuid.uuid4()
    acc = _Accumulator()
    acc.add_venue(liked, 2)
    acc.add_venue(disliked, 4)
    acc.add_sports([Sport.FOOTBALL], 6)
    profile = _finish(acc, played={liked, disliked}, avoided={disliked})
    assert profile.venues == {liked: 1.0}
    assert profile.avoided_venues == {disliked} and profile.played_venues == {liked}
    assert profile.confidence == 1.0 and profile.weekdays == frozenset() and profile.hour is None
