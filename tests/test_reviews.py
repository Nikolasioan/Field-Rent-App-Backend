from datetime import timedelta

from httpx import AsyncClient
from sqlalchemy import update

from app.core.database import SessionFactory
from app.modules.bookings.models import Booking
from tests.conftest import API, local_dt, next_weekday_date, register, setup_venue


async def _played(client: AsyncClient, venue: dict, player: dict, hour: int = 18) -> None:
    """Create a booking and move it into the past, as if the match had been played."""
    payload = {
        "field_id": venue["field"]["id"],
        "start_at": local_dt(next_weekday_date(), hour).isoformat(),
        "payment_method": "on_site",
    }
    resp = await client.post(f"{API}/bookings", headers=player["headers"], json=payload)
    async with SessionFactory() as session, session.begin():
        await session.execute(
            update(Booking)
            .where(Booking.id == resp.json()["booking"]["id"])
            .values(start_at=Booking.start_at - timedelta(days=10), end_at=Booking.end_at - timedelta(days=10))
        )


async def test_review_requires_played_booking(client: AsyncClient):
    venue = await setup_venue(client)
    player = await register(client)
    cid = venue["company"]["id"]
    resp = await client.put(f"{API}/companies/{cid}/reviews/mine", headers=player["headers"], json={"rating": 1})
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "review_requires_booking"


async def test_review_rating_reply_flow(client: AsyncClient):
    venue = await setup_venue(client)
    cid = venue["company"]["id"]
    alice, bob = await register(client, full_name="Alice Papadopoulou"), await register(client)
    await _played(client, venue, alice, 18)
    await _played(client, venue, bob, 19)

    r1 = await client.put(
        f"{API}/companies/{cid}/reviews/mine", headers=alice["headers"], json={"rating": 5, "comment": "Great pitch"}
    )
    assert r1.status_code == 200 and r1.json()["author_name"] == "Alice P."
    await client.put(f"{API}/companies/{cid}/reviews/mine", headers=bob["headers"], json={"rating": 2})
    # Editing replaces, it doesn't add a second review
    await client.put(f"{API}/companies/{cid}/reviews/mine", headers=bob["headers"], json={"rating": 4})

    summary = (await client.get(f"{API}/companies/{cid}/reviews/summary", headers=alice["headers"])).json()
    assert summary["rating_count"] == 2 and summary["rating_avg"] == "4.50"
    assert summary["distribution"]["5"] == 1 and summary["my_review"]["rating"] == 5 and summary["can_review"]

    review_id = r1.json()["id"]
    other_owner = await register(client, "owner")
    assert (
        await client.put(f"{API}/owner/reviews/{review_id}/reply", headers=other_owner["headers"], json={"reply": "x"})
    ).status_code == 404
    reply = await client.put(f"{API}/owner/reviews/{review_id}/reply", headers=venue["h"], json={"reply": "Thanks!"})
    assert reply.json()["owner_reply"] == "Thanks!"

    listing = (await client.get(f"{API}/companies/{cid}/reviews", params={"sort": "lowest"})).json()
    assert [r["rating"] for r in listing["items"]] == [4, 5]
    assert all("email" not in r and "user_id" not in r for r in listing["items"])

    await client.delete(f"{API}/companies/{cid}/reviews/mine", headers=bob["headers"])
    company = (await client.get(f"{API}/companies/{cid}")).json()
    assert company["rating_count"] == 1 and company["rating_avg"] == "5.00"


async def test_owner_cannot_review_own_company(client: AsyncClient):
    venue = await setup_venue(client)
    resp = await client.put(
        f"{API}/companies/{venue['company']['id']}/reviews/mine", headers=venue["h"], json={"rating": 5}
    )
    assert resp.status_code == 403
