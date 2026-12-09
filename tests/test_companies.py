import io

from httpx import AsyncClient
from PIL import Image

from tests.conftest import API, register, setup_venue


async def test_player_cannot_create_company(client: AsyncClient):
    player = await register(client)
    resp = await client.post(
        f"{API}/owner/companies",
        headers=player["headers"],
        json={"name": "X", "phone": "+30 210 1234567", "address": "Main 1", "city": "Athens"},
    )
    assert resp.status_code == 403


async def test_public_search_and_detail(client: AsyncClient):
    venue = await setup_venue(client)
    resp = await client.get(f"{API}/companies", params={"sport": "football", "q": "arena"})
    assert resp.status_code == 200
    page = resp.json()
    assert page["total"] == 1
    item = page["items"][0]
    assert item["sports"] == ["football"] and item["min_price_cents"] == 4000

    assert (await client.get(f"{API}/companies", params={"sport": "tennis"})).json()["total"] == 0
    near = await client.get(f"{API}/companies", params={"lat": 37.97, "lng": 23.73, "radius_km": 5, "sort": "distance"})
    assert near.json()["items"][0]["distance_km"] < 5
    far = await client.get(f"{API}/companies", params={"lat": 40.64, "lng": 22.94, "radius_km": 5})
    assert far.json()["total"] == 0

    detail = (await client.get(f"{API}/companies/{venue['company']['id']}")).json()
    assert detail["contact"]["phone"] == "+30 210 1234567"
    assert detail["fields"][0]["name"] == "Pitch 1"
    assert "stripe_account_connected" not in detail  # owner-only info is not public


async def test_like_wildcards_are_escaped(client: AsyncClient):
    await setup_venue(client)
    assert (await client.get(f"{API}/companies", params={"q": "%"})).json()["total"] == 0


async def test_other_owner_cannot_touch_company_or_field(client: AsyncClient):
    venue = await setup_venue(client)
    intruder = await register(client, "owner")
    h = intruder["headers"]
    cid, fid = venue["company"]["id"], venue["field"]["id"]
    assert (await client.patch(f"{API}/owner/companies/{cid}", headers=h, json={"name": "Hacked"})).status_code == 404
    assert (await client.patch(f"{API}/owner/fields/{fid}", headers=h, json={"base_price_cents": 1})).status_code == 404
    assert (
        await client.get(
            f"{API}/owner/companies/{cid}/bookings",
            headers=h,
            params={"date_from": "2027-01-01", "date_to": "2027-01-02"},
        )
    ).status_code == 404
    resp = await client.post(
        f"{API}/owner/fields/{fid}/rules",
        headers=h,
        json={"weekdays": [1], "start_time": "06:00", "end_time": "07:00"},
    )
    assert resp.status_code == 404


async def test_owner_cannot_set_protected_fields(client: AsyncClient):
    venue = await setup_venue(client)
    cid = venue["company"]["id"]
    for payload in ({"rating_avg": 5}, {"stripe_charges_enabled": True}, {"owner_id": venue["owner"]["user"]["id"]}):
        resp = await client.patch(f"{API}/owner/companies/{cid}", headers=venue["h"], json=payload)
        assert resp.status_code == 422


async def test_image_upload_is_validated_and_reencoded(client: AsyncClient):
    venue = await setup_venue(client)
    cid = venue["company"]["id"]
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), "green").save(buf, format="JPEG")
    resp = await client.put(
        f"{API}/owner/companies/{cid}/images/cover",
        headers=venue["h"],
        files={"file": ("../../evil.php", buf.getvalue(), "image/jpeg")},
    )
    assert resp.status_code == 200, resp.text
    url = resp.json()["cover_url"]
    assert url.endswith(".webp") and "evil" not in url

    resp = await client.put(
        f"{API}/owner/companies/{cid}/images/logo",
        headers=venue["h"],
        files={"file": ("x.jpg", b"<?php system($_GET['c']); ?>", "image/jpeg")},
    )
    assert resp.status_code == 422


async def test_schedule_rules_cannot_overlap(client: AsyncClient):
    venue = await setup_venue(client)
    fid = venue["field"]["id"]
    resp = await client.post(
        f"{API}/owner/fields/{fid}/rules",
        headers=venue["h"],
        json={"weekdays": [3], "start_time": "22:00", "end_time": "00:00"},
    )
    assert resp.status_code == 409
    resp = await client.post(
        f"{API}/owner/fields/{fid}/rules",
        headers=venue["h"],
        json={"weekdays": [3], "start_time": "23:00", "end_time": "00:00", "slot_minutes": 60},
    )
    assert resp.status_code == 201
    bad = await client.post(
        f"{API}/owner/fields/{fid}/rules",
        headers=venue["h"],
        json={"weekdays": [3], "start_time": "10:00", "end_time": "09:00"},
    )
    assert bad.status_code == 422


async def test_copy_rules_to_another_field(client: AsyncClient):
    venue = await setup_venue(client)
    resp = await client.post(
        f"{API}/owner/companies/{venue['company']['id']}/fields",
        headers=venue["h"],
        json={"name": "Pitch 2", "sport": "football", "base_price_cents": 4000},
    )
    second = resp.json()["id"]
    resp = await client.post(
        f"{API}/owner/fields/{venue['field']['id']}/rules/copy",
        headers=venue["h"],
        json={"target_field_ids": [second]},
    )
    assert resp.status_code == 200 and resp.json()["copied"] == 1
    schedule = (await client.get(f"{API}/owner/fields/{second}/schedule", headers=venue["h"])).json()
    assert len(schedule["rules"]) == 1


async def test_favorites(client: AsyncClient):
    venue = await setup_venue(client)
    player = await register(client)
    cid = venue["company"]["id"]
    assert (await client.put(f"{API}/me/favorites/{cid}", headers=player["headers"])).status_code == 204
    assert (await client.put(f"{API}/me/favorites/{cid}", headers=player["headers"])).status_code == 204
    favs = (await client.get(f"{API}/me/favorites", headers=player["headers"])).json()
    assert favs["total"] == 1 and favs["items"][0]["is_favorite"] is True
    detail = (await client.get(f"{API}/companies/{cid}", headers=player["headers"])).json()
    assert detail["is_favorite"] is True


async def test_from_price_includes_cheaper_opening_hours(client: AsyncClient):
    venue = await setup_venue(client)  # 40.00 base price
    field_id = venue["field"]["id"]
    rule = {"weekdays": [1, 2, 3, 4, 5], "start_time": "07:00", "end_time": "08:00", "slot_minutes": 60}

    async def from_price() -> int:
        return (await client.get(f"{API}/companies")).json()["items"][0]["min_price_cents"]

    resp = await client.post(
        f"{API}/owner/fields/{field_id}/rules", headers=venue["h"], json={**rule, "price_cents": 3000}
    )
    assert resp.status_code == 201, resp.text
    assert await from_price() == 3000  # early-morning off-peak price

    # Paused hours and hours that have ended don't count.
    await client.put(
        f"{API}/owner/rules/{resp.json()['id']}",
        headers=venue["h"],
        json={**rule, "price_cents": 3000, "is_active": False},
    )
    assert await from_price() == 4000
    ended = {**rule, "start_time": "06:00", "end_time": "07:00", "price_cents": 2000, "valid_until": "2020-01-31"}
    resp = await client.post(f"{API}/owner/fields/{field_id}/rules", headers=venue["h"], json=ended)
    assert resp.status_code == 201, resp.text
    assert await from_price() == 4000


def test_sports_are_listed_main_sport_first() -> None:
    from app.modules.companies.service import sports_by_use
    from app.modules.fields.models import Sport

    padel_club = [Sport.TENNIS, Sport.PADEL, Sport.PADEL, Sport.PADEL]
    assert sports_by_use(padel_club) == [Sport.PADEL, Sport.TENNIS]
    assert sports_by_use([Sport.BASKETBALL, Sport.FOOTBALL]) == [Sport.FOOTBALL, Sport.BASKETBALL]  # tie: usual order
    assert sports_by_use([]) == []
