"""The owner dashboard: today's numbers and the period insights, and who may see them."""

from datetime import date, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.core.database import SessionFactory
from app.modules.insights import periods
from app.modules.insights.periods import Period
from app.modules.notifications.models import Notification
from tests.conftest import API, TZ, local_dt, next_weekday_date, register, setup_venue
from tests.test_manual_bookings import manual, move_to


async def _played_week(client: AsyncClient) -> dict[str, Any]:
    """A venue with one finished week: an app booking (unpaid), a paid phone booking, a walk-in
    nobody came to and a booking the player cancelled. Returns the venue and that week's day."""
    venue = await setup_venue(client)
    fid, h = venue["field"]["id"], venue["h"]
    day = next_weekday_date(2)
    player = await register(client)

    async def app_booking(hour: int) -> str:
        resp = await client.post(
            f"{API}/bookings",
            headers=player["headers"],
            json={"field_id": fid, "start_at": local_dt(day, hour).isoformat(), "payment_method": "on_site"},
        )
        assert resp.status_code == 201, resp.text
        return str(resp.json()["booking"]["id"])

    async def desk_booking(hour: int, **extra: Any) -> str:
        body = manual(local_dt(day, hour), customer_name=f"Desk {hour}", customer_phone=f"69000000{hour}", **extra)
        resp = await client.post(f"{API}/owner/fields/{fid}/bookings", headers=h, json=body)
        assert resp.status_code == 201, resp.text
        return str(resp.json()["id"])

    played = next_weekday_date(-12)
    ids = {
        "app": await app_booking(18),
        "phone": await desk_booking(19, mark_paid=True),
        "walk_in": await desk_booking(20, source="walk_in"),
        "cancelled": await app_booking(21),
    }
    assert (
        await client.post(f"{API}/bookings/{ids['cancelled']}/cancel", headers=player["headers"], json={})
    ).status_code == 200
    for key, hour in (("app", 18), ("phone", 19), ("walk_in", 20), ("cancelled", 21)):
        await move_to(ids[key], played, hour)
    assert (await client.post(f"{API}/owner/bookings/{ids['walk_in']}/no-show", headers=h)).status_code == 200
    return {**venue, "day": played, "ids": ids}


async def test_week_insights_add_up(client: AsyncClient) -> None:
    venue = await _played_week(client)
    cid, h, day = venue["company"]["id"], venue["h"], venue["day"]
    resp = await client.get(
        f"{API}/owner/companies/{cid}/insights", headers=h, params={"period": "week", "date": day.isoformat()}
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["is_current"] is False and data["granularity"] == "day"
    assert date.fromisoformat(data["start"]).weekday() == 0
    s = data["summary"]
    assert s["bookings"] == {"value": 3, "previous": None}  # nothing the week before to compare with
    assert s["revenue_cents"]["value"] == 8000  # the walk-in nobody came to earned nothing
    assert s["avg_booking_cents"]["value"] == 4000
    assert s["hours_booked"]["value"] == 3
    assert s["cancellations"] == 1 and s["cancelled_by_players"] == 1
    assert s["cancellation_rate_percent"]["value"] == 25.0
    assert s["no_shows"] == 1 and s["no_show_rate_percent"]["value"] == 33.3
    assert s["occupancy_percent"]["value"] == round(180 / (15 * 60 * 7) * 100, 1)  # open 08-23 every day
    assert data["payments"] == {
        "online_cents": 0,
        "at_venue_cents": 4000,
        "to_collect_cents": 4000,
        "lost_to_no_shows_cents": 4000,
    }
    assert {c["source"]: (c["bookings"], c["revenue_cents"]) for c in data["channels"]} == {
        "app": (1, 4000),
        "phone": (1, 4000),
        "walk_in": (1, 0),
    }
    assert len(data["series"]) == 7 and sum(b["revenue_cents"] for b in data["series"]) == 8000
    weekday = day.isoweekday()
    cells = {(c["weekday"], c["hour"]): c for c in data["heatmap"]}
    assert cells[(weekday, 18)]["booked_minutes"] == 60 and cells[(weekday, 18)]["offered_minutes"] == 60
    assert cells[(weekday, 21)]["booked_minutes"] == 0  # cancelled
    assert (weekday, 7) not in cells  # closed hours aren't shown
    assert data["fields"][0]["revenue_cents"] == 8000 and data["fields"][0]["bookings"] == 3
    assert data["customers"]["total"] == 3 and data["customers"]["new"] == 3
    assert data["reviews"]["distribution"] == {"1": 0, "2": 0, "3": 0, "4": 0, "5": 0}

    # The next week compares with this one
    nxt = await client.get(
        f"{API}/owner/companies/{cid}/insights",
        headers=h,
        params={"period": "week", "date": (day + timedelta(days=7)).isoformat()},
    )
    assert nxt.json()["summary"]["revenue_cents"]["previous"] == 8000


async def test_insights_for_one_field_and_longer_periods(client: AsyncClient) -> None:
    venue = await _played_week(client)
    cid, h, day = venue["company"]["id"], venue["h"], venue["day"]
    url = f"{API}/owner/companies/{cid}/insights"
    one = await client.get(
        url, headers=h, params={"period": "month", "date": day.isoformat(), "field_id": venue["field"]["id"]}
    )
    assert one.status_code == 200 and one.json()["summary"]["bookings"]["value"] == 3
    year = (await client.get(url, headers=h, params={"period": "year", "date": day.isoformat()})).json()
    assert year["granularity"] == "month" and len(year["series"]) == 12
    quarter = (await client.get(url, headers=h, params={"period": "quarter", "date": day.isoformat()})).json()
    assert quarter["granularity"] == "week" and 13 <= len(quarter["series"]) <= 14
    current = (await client.get(url, headers=h)).json()
    assert current["period"] == "month" and current["is_current"] is True


async def test_custom_range(client: AsyncClient) -> None:
    venue = await _played_week(client)
    cid, h, day = venue["company"]["id"], venue["h"], venue["day"]
    url = f"{API}/owner/companies/{cid}/insights"
    first, last = day - timedelta(days=2), day + timedelta(days=4)
    resp = await client.get(
        url, headers=h, params={"period": "custom", "date": first.isoformat(), "end": last.isoformat()}
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["period"] == "custom" and data["granularity"] == "day"
    assert data["start"] == first.isoformat() and data["end"] == (last + timedelta(days=1)).isoformat()
    # Compared with the same number of days just before
    assert data["previous_start"] == (first - timedelta(days=7)).isoformat()
    assert data["previous_end"] == first.isoformat()
    assert len(data["series"]) == 7 and data["summary"]["bookings"]["value"] == 3
    assert data["summary"]["revenue_cents"]["value"] == 8000

    # The days right after see those bookings as the previous stretch
    after = await client.get(
        url,
        headers=h,
        params={
            "period": "custom",
            "date": (last + timedelta(days=1)).isoformat(),
            "end": (last + timedelta(days=7)).isoformat(),
        },
    )
    assert after.json()["summary"]["revenue_cents"]["previous"] == 8000

    # One day is a range too; longer ranges get weekly, then monthly bars
    one = await client.get(url, headers=h, params={"period": "custom", "date": day.isoformat(), "end": day.isoformat()})
    assert one.status_code == 200 and len(one.json()["series"]) == 1
    weeks = await client.get(
        url,
        headers=h,
        params={"period": "custom", "date": first.isoformat(), "end": (first + timedelta(days=89)).isoformat()},
    )
    assert weeks.json()["granularity"] == "week"
    months = await client.get(
        url,
        headers=h,
        params={"period": "custom", "date": first.isoformat(), "end": (first + timedelta(days=365)).isoformat()},
    )
    assert months.json()["granularity"] == "month"
    assert sum(b["bookings"] for b in months.json()["series"]) == 3


async def test_custom_range_is_checked(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    url = f"{API}/owner/companies/{venue['company']['id']}/insights"
    today = datetime.now(TZ).date()

    async def code(**params: str) -> str:
        resp = await client.get(url, headers=venue["h"], params=params)
        assert resp.status_code == 422, resp.text
        return str(resp.json()["error"]["code"])

    assert await code(period="custom") == "custom_range_required"
    assert await code(period="custom", date=today.isoformat()) == "custom_range_required"
    assert await code(period="custom", date=today.isoformat(), end=(today - timedelta(days=1)).isoformat()) == (
        "custom_range_reversed"
    )
    too_long = (today + timedelta(days=366)).isoformat()
    assert await code(period="custom", date=today.isoformat(), end=too_long) == "custom_range_too_long"
    assert await code(period="custom", date="2010-01-01", end="2010-01-05") == "date_out_of_range"
    assert await code(period="month", end=today.isoformat()) == "end_not_allowed"


async def test_today_summary(client: AsyncClient) -> None:
    venue = await _played_week(client)
    cid, h, fid = venue["company"]["id"], venue["h"], venue["field"]["id"]
    today = datetime.now(TZ).date()
    late = min(max(datetime.now(TZ).hour + 2, 9), 22)  # within the 08:00-23:00 hours, still ahead
    if datetime.now(TZ).hour < 21:
        body = manual(local_dt(today, late))
        assert (await client.post(f"{API}/owner/fields/{fid}/bookings", headers=h, json=body)).status_code == 201
    data = (await client.get(f"{API}/owner/companies/{cid}/dashboard", headers=h)).json()
    assert data["to_collect_cents"] == 4000 and data["to_collect_count"] == 1  # the unpaid app booking
    assert data["reviews_awaiting_reply"] == 0
    if datetime.now(TZ).hour < 21:
        assert data["today_bookings"] == 1 and data["today_revenue_cents"] == 4000
        assert data["today_occupancy_percent"] > 0
    assert data["today_free_slots"] >= 0


async def test_only_the_owner_sees_the_numbers(client: AsyncClient) -> None:
    venue = await setup_venue(client)
    other = await setup_venue(client)
    player = await register(client)
    cid = venue["company"]["id"]
    for path in ("dashboard", "insights"):
        url = f"{API}/owner/companies/{cid}/{path}"
        assert (await client.get(url, headers=other["h"])).status_code == 404
        assert (await client.get(url, headers=player["headers"])).status_code == 403
        assert (await client.get(url)).status_code == 401
    # Another venue's field can't be used as a filter to peek at it
    url = f"{API}/owner/companies/{cid}/insights"
    peek = await client.get(url, headers=venue["h"], params={"field_id": other["field"]["id"]})
    assert peek.status_code == 404
    assert (await client.get(url, headers=venue["h"], params={"period": "decade"})).status_code == 422
    far = await client.get(url, headers=venue["h"], params={"date": "2010-01-01"})
    assert far.status_code == 422 and far.json()["error"]["code"] == "date_out_of_range"


async def test_weekly_summary_notification(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.insights import service, weekly

    venue = await _played_week(client)
    monday = periods.period_range(Period.WEEK, venue["day"]).end
    fake_now = local_dt(monday, 10)
    monkeypatch.setattr(weekly, "utcnow", lambda: fake_now)
    monkeypatch.setattr(service, "utcnow", lambda: fake_now)

    await weekly.queue_weekly_summaries()
    await weekly.queue_weekly_summaries()  # never twice
    async with SessionFactory() as session:
        rows = (await session.scalars(select(Notification).where(Notification.type == "venue_weekly_summary"))).all()
    assert len(rows) == 1
    data = rows[0].data
    assert str(rows[0].user_id) == venue["owner"]["user"]["id"]
    assert data["bookings"] == 3 and data["revenue"] == "80 EUR" and data["to_collect"] == "40 EUR"

    # Before 09:00 on Monday, nothing goes out
    early = local_dt(monday + timedelta(days=7), 8)
    monkeypatch.setattr(weekly, "utcnow", lambda: early)
    async with SessionFactory() as session:
        before = await session.scalar(select(func.count()).select_from(Notification))
    await weekly.queue_weekly_summaries()
    async with SessionFactory() as session:
        assert await session.scalar(select(func.count()).select_from(Notification)) == before


def test_periods() -> None:
    d = date(2026, 12, 10)
    assert periods.period_range(Period.WEEK, d) == periods.DayRange(date(2026, 12, 7), date(2026, 12, 14))
    assert periods.period_range(Period.QUARTER, d) == periods.DayRange(date(2026, 10, 1), date(2027, 1, 1))
    month = periods.period_range(Period.MONTH, date(2026, 3, 31))
    assert periods.previous_range(Period.MONTH, month) == periods.DayRange(date(2026, 2, 1), date(2026, 3, 1))
    quarter_weeks = periods.buckets(Period.QUARTER, periods.period_range(Period.QUARTER, d))
    assert quarter_weeks[0].start == date(2026, 10, 1) and quarter_weeks[-1].end == date(2027, 1, 1)
    assert all((b.end - b.start).days <= 7 for b in quarter_weeks)
    custom = periods.custom_range(date(2026, 10, 1), date(2026, 12, 10))
    assert periods.previous_range(Period.CUSTOM, custom) == periods.DayRange(date(2026, 7, 22), date(2026, 10, 1))
    assert periods.granularity(Period.CUSTOM, custom) == periods.Granularity.WEEK
    custom_weeks = periods.buckets(Period.CUSTOM, custom)
    assert custom_weeks[0] == periods.DayRange(date(2026, 10, 1), date(2026, 10, 5))  # Thursday to Monday
    assert custom_weeks[-1] == periods.DayRange(date(2026, 12, 7), date(2026, 12, 11))
    year = periods.custom_range(date(2026, 3, 15), date(2027, 3, 14))
    months = periods.buckets(Period.CUSTOM, year)
    assert len(months) == 13 and months[0].end == date(2026, 4, 1) and months[-1].end == year.end
