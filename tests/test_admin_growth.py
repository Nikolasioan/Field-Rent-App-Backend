"""Growth statistics: which days people use the app, and the numbers built on it."""

from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.core.database import SessionFactory
from app.core.time import platform_today
from app.modules.users.models import User, UserActivityDay
from tests.admin_support import ADMIN, Clock, signed_in
from tests.conftest import API, local_dt, next_weekday_date, register, setup_venue

pytestmark = pytest.mark.usefixtures("clock")


async def _days(user_id: str) -> list:
    async with SessionFactory() as session:
        return list(await session.scalars(select(UserActivityDay.day).where(UserActivityDay.user_id == user_id)))


async def test_activity_is_recorded_once_a_day(client: AsyncClient):
    player = await register(client)
    uid = player["user"]["id"]
    for _ in range(3):
        assert (await client.get(f"{API}/me", headers=player["headers"])).status_code == 200
    assert await _days(uid) == [platform_today()]

    # A new day writes a new row.
    async with SessionFactory() as session, session.begin():
        await session.execute(
            update(User).where(User.id == uid).values(last_active_on=platform_today() - timedelta(days=1))
        )
    await client.get(f"{API}/me", headers=player["headers"])
    assert await _days(uid) == [platform_today()]  # same day: the row already existed, nothing breaks


async def test_growth_numbers(client: AsyncClient, clock: Clock):
    venue = await setup_venue(client)
    today = platform_today()

    # A returning player: signed up 10 days ago, came back yesterday and today, books twice.
    regular = await register(client)
    rid = regular["user"]["id"]
    async with SessionFactory() as session, session.begin():
        user = await session.get(User, rid)
        assert user is not None
        user.created_at = user.created_at - timedelta(days=10)
        session.add_all([UserActivityDay(user_id=rid, day=today - timedelta(days=d)) for d in (10, 1)])
    for hour in (18, 19):
        resp = await client.post(
            f"{API}/bookings",
            headers=regular["headers"],
            json={
                "field_id": venue["field"]["id"],
                "start_at": local_dt(next_weekday_date(), hour).isoformat(),
                "payment_method": "on_site",
            },
        )
        assert resp.status_code == 201, resp.text

    # A brand-new player who only looks around.
    newcomer = await register(client)
    await client.get(f"{API}/me", headers=newcomer["headers"])

    admin = await signed_in(client, clock)
    resp = await client.get(f"{ADMIN}/growth", params={"days": 30}, headers=admin.headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()

    assert data["today"]["signed_up"] == 2  # the owner and the newcomer
    assert data["today"]["active_users"] >= 2
    assert data["today"]["returning_users"] == 1  # the regular
    assert data["today"]["bookings"] == 2 and data["today"]["first_bookings"] == 1
    assert data["yesterday"]["active_users"] == 1
    assert (
        data["active"]["daily"] >= 2
        and data["active"]["monthly"] >= data["active"]["weekly"] >= data["active"]["daily"]
    )

    point = data["activity"][-1]
    assert point["day"] == today.isoformat() and point["returning_users"] == 1 and point["new_users"] == 2
    assert len(data["activity"]) == 30

    assert data["bookers"] == {
        "bookers": 1,
        "repeat_bookers": 1,
        "repeat_percent": 100,
        "returning_bookers": 0,
        "bookings_per_booker": 2.0,
    }
    # The regular signed up 10 days ago and booked today: not within the first week.
    assert data["activation"]["signed_up"] == 1 and data["activation"]["booked_in_first_week"] == 0
    assert sum(m["users"] for m in data["sign_up_methods"]) == 3
    assert len(data["retention"]) == 8 and data["retention"][-1]["weeks"] == []
    assert data["health"]["bookings"] == 2 and data["health"]["live_venues"] == 1
    assert sum(cell["bookings"] for cell in data["peak_hours"]) == 2
    assert data["cities"][0]["city"] == "Athens" and data["cities"][0]["bookings"] == 2


async def test_growth_needs_an_admin(client: AsyncClient):
    player = await register(client)
    assert (await client.get(f"{ADMIN}/growth", headers=player["headers"])).status_code == 401
