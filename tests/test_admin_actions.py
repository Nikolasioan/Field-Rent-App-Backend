"""What admins can do: users, venues, bookings and refunds, reviews, leagues, the team, the dashboard."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.database import SessionFactory
from app.modules.admin.models import AdminAuditLog, AdminRole
from app.modules.companies.models import Company
from tests.admin_support import ADMIN, Clock, complete_setup, setup_token, signed_in, step_up
from tests.conftest import API, FakeGateway, last_email, local_dt, next_weekday_date, register, setup_venue
from tests.test_payments import _book_online, _online_venue, _webhook
from tests.test_reviews import _played

pytestmark = pytest.mark.usefixtures("clock")


async def _audit(action: str) -> AdminAuditLog:
    async with SessionFactory() as session:
        entry = await session.scalar(
            select(AdminAuditLog).where(AdminAuditLog.action == action).order_by(AdminAuditLog.id.desc())
        )
    assert entry is not None, f"no audit entry {action}"
    return entry


async def test_suspend_and_reinstate_user(client: AsyncClient, clock: Clock):
    player = await register(client)
    admin = await signed_in(client, clock)
    uid = player["user"]["id"]

    found = (await client.get(f"{ADMIN}/users", params={"q": player["email"][:8]})).json()
    assert any(u["id"] == uid for u in found["items"])

    await step_up(client, admin)
    resp = await client.post(f"{ADMIN}/users/{uid}/suspend", headers=admin.headers, json={"reason": "Fake bookings"})
    assert resp.status_code == 200 and resp.json()["status"] == "suspended"
    assert "Fake bookings" in (await last_email(player["email"])).text

    # Its tokens stop at once, and signing in says why (only after the right password).
    assert (await client.get(f"{API}/me", headers=player["headers"])).status_code == 401
    login = await client.post(f"{API}/auth/login", json={"email": player["email"], "password": "Secret123"})
    assert login.status_code == 403 and login.json()["error"]["code"] == "account_suspended"
    wrong = await client.post(f"{API}/auth/login", json={"email": player["email"], "password": "Wrong1234"})
    assert wrong.json()["error"]["code"] == "invalid_credentials"

    entry = await _audit("user.suspended")
    assert entry.reason == "Fake bookings" and entry.target_id == uid and entry.admin_email == admin.email

    again = await client.post(f"{ADMIN}/users/{uid}/suspend", headers=admin.headers, json={"reason": "Again"})
    assert again.status_code == 409
    back = await client.post(f"{ADMIN}/users/{uid}/reinstate", headers=admin.headers, json={"reason": "Appeal ok"})
    assert back.status_code == 200 and back.json()["status"] == "active"
    login = await client.post(f"{API}/auth/login", json={"email": player["email"], "password": "Secret123"})
    assert login.status_code == 200


async def test_user_detail_and_sign_out_everywhere(client: AsyncClient, clock: Clock):
    venue = await setup_venue(client)
    player = await register(client)
    await client.post(
        f"{API}/bookings",
        headers=player["headers"],
        json={
            "field_id": venue["field"]["id"],
            "start_at": local_dt(next_weekday_date(), 18).isoformat(),
            "payment_method": "on_site",
        },
    )
    admin = await signed_in(client, clock)
    detail = (await client.get(f"{ADMIN}/users/{player['user']['id']}")).json()
    assert detail["stats"]["bookings"] == 1 and detail["stats"]["upcoming"] == 1
    assert detail["recent_bookings"][0]["company_name"] == "Arena Sports"
    assert len(detail["sessions"]) == 1
    owner = (await client.get(f"{ADMIN}/users/{venue['owner']['user']['id']}")).json()
    assert owner["role"] == "owner" and owner["venues"][0]["name"] == "Arena Sports"

    await step_up(client, admin)
    resp = await client.post(
        f"{ADMIN}/users/{player['user']['id']}/sign-out", headers=admin.headers, json={"reason": "Lost phone"}
    )
    assert resp.status_code == 200 and resp.json()["sessions"] == []
    assert (await client.get(f"{API}/me", headers=player["headers"])).status_code == 401


async def test_venue_check_suspend_and_reinstate(client: AsyncClient, clock: Clock):
    venue = await setup_venue(client)
    cid = venue["company"]["id"]
    player = await register(client)
    booked = await client.post(
        f"{API}/bookings",
        headers=player["headers"],
        json={
            "field_id": venue["field"]["id"],
            "start_at": local_dt(next_weekday_date(), 18).isoformat(),
            "payment_method": "on_site",
        },
    )
    assert booked.status_code == 201
    admin = await signed_in(client, clock)

    queue = (await client.get(f"{ADMIN}/venues", params={"status": "to_check"})).json()
    assert [v["id"] for v in queue["items"]] == [cid]
    checked = await client.post(f"{ADMIN}/venues/{cid}/checked", headers=admin.headers, json={})
    assert checked.json()["reviewed_by_name"] == "Ada Admin"
    assert (await client.get(f"{ADMIN}/venues", params={"status": "to_check"})).json()["total"] == 0

    await step_up(client, admin)
    resp = await client.post(
        f"{ADMIN}/venues/{cid}/suspend",
        headers=admin.headers,
        json={"reason": "Fake listing", "cancel_upcoming_bookings": True},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["is_suspended"] and not body["is_active"] and body["stats"]["upcoming"] == 0
    assert "Fake listing" in (await last_email(venue["owner"]["email"])).text
    assert "SportSpot support cancelled" in (await last_email(player["email"])).text

    # Hidden from players, and the owner can't show it again.
    assert (await client.get(f"{API}/companies/{cid}")).status_code == 404
    show = await client.patch(f"{API}/owner/companies/{cid}", headers=venue["h"], json={"is_active": True})
    assert show.status_code == 403 and show.json()["error"]["code"] == "venue_suspended"
    mine = (await client.get(f"{API}/owner/companies/{cid}", headers=venue["h"])).json()
    assert mine["is_suspended"] and mine["suspension_reason"] == "Fake listing"

    back = await client.post(f"{ADMIN}/venues/{cid}/reinstate", headers=admin.headers, json={"reason": "Verified"})
    assert back.status_code == 200 and back.json()["is_active"]
    assert (await client.get(f"{API}/companies/{cid}")).status_code == 200
    assert (await _audit("venue.suspended")).details["cancelled_bookings"] == 1


async def test_admin_cancels_and_refunds_card_booking(client: AsyncClient, clock: Clock, gateway: FakeGateway):
    venue = await _online_venue(client)
    player = await register(client)
    created = await _book_online(client, venue, player)
    booking_id = created["booking"]["id"]
    await _webhook(
        client, "evt_1", "payment_intent.succeeded", {"id": "pi_1", "amount_received": 4000, "status": "succeeded"}
    )
    admin = await signed_in(client, clock)

    found = (await client.get(f"{ADMIN}/bookings", params={"q": created["booking"]["reference"]})).json()
    assert found["total"] == 1
    detail = (await client.get(f"{ADMIN}/bookings/{booking_id}")).json()
    assert detail["status"] == "confirmed" and detail["refundable_cents"] == 4000 and detail["can_cancel"]

    # Partial refund first: the booking stays.
    no_step = await client.post(
        f"{ADMIN}/bookings/{booking_id}/refund", headers=admin.headers, json={"amount_cents": 1000, "reason": "Late"}
    )
    assert no_step.json()["error"]["code"] == "step_up_required"
    await step_up(client, admin)
    too_much = await client.post(
        f"{ADMIN}/bookings/{booking_id}/refund", headers=admin.headers, json={"amount_cents": 5000, "reason": "x x"}
    )
    assert too_much.status_code == 422 and too_much.json()["error"]["code"] == "refund_too_large"
    partial = await client.post(
        f"{ADMIN}/bookings/{booking_id}/refund",
        headers=admin.headers,
        json={"amount_cents": 1000, "reason": "Lights were off"},
    )
    assert partial.status_code == 200
    assert partial.json()["refundable_cents"] == 3000 and partial.json()["payments"][0]["state"] == "partially_refunded"
    assert gateway.refunds[-1] == ("pi_1", 1000)

    cancelled = await client.post(
        f"{ADMIN}/bookings/{booking_id}/cancel", headers=admin.headers, json={"reason": "Venue closed by storm"}
    )
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled" and body["cancelled_by"] == "system"
    assert body["payment_status"] == "refunded" and body["refundable_cents"] == 0
    assert gateway.refunds[-1] == ("pi_1", 3000)
    assert (await _audit("payment.refunded")).details["amount_cents"] == 1000

    payments = (await client.get(f"{ADMIN}/payments", params={"state": "refunded"})).json()
    assert payments["total"] == 1 and payments["items"][0]["booking_reference"] == created["booking"]["reference"]


async def test_remove_review_and_reply(client: AsyncClient, clock: Clock):
    venue = await setup_venue(client)
    cid = venue["company"]["id"]
    alice, bob = await register(client), await register(client)
    await _played(client, venue, alice, 18)
    await _played(client, venue, bob, 19)
    await client.put(
        f"{API}/companies/{cid}/reviews/mine", headers=alice["headers"], json={"rating": 1, "comment": "Spam"}
    )
    await client.put(
        f"{API}/companies/{cid}/reviews/mine", headers=bob["headers"], json={"rating": 5, "comment": "Great"}
    )
    admin = await signed_in(client, clock)

    low = (await client.get(f"{ADMIN}/reviews", params={"rating_max": 2})).json()
    assert low["total"] == 1 and low["items"][0]["comment"] == "Spam"
    resp = await client.post(
        f"{ADMIN}/reviews/{low['items'][0]['id']}/remove", headers=admin.headers, json={"reason": "Spam text"}
    )
    assert resp.status_code == 204
    summary = (await client.get(f"{API}/companies/{cid}/reviews/summary")).json()
    assert summary["rating_count"] == 1 and summary["rating_avg"] == 5
    assert (await _audit("review.removed")).details["review"]["comment"] == "Spam"
    assert "Spam text" in (await last_email(alice["email"])).text

    bob_review = (await client.get(f"{ADMIN}/reviews")).json()["items"][0]
    await client.put(f"{API}/owner/reviews/{bob_review['id']}/reply", headers=venue["h"], json={"reply": "Rude reply"})
    removed = await client.post(
        f"{ADMIN}/reviews/{bob_review['id']}/remove-reply", headers=admin.headers, json={"reason": "Insulting"}
    )
    assert removed.status_code == 200 and removed.json()["owner_reply"] is None


async def test_remove_league(client: AsyncClient, clock: Clock):
    organizer = await register(client)
    league = (
        await client.post(
            f"{API}/leagues",
            headers=organizer["headers"],
            json={"name": "Bad League", "sport": "football", "format": "round_robin"},
        )
    ).json()
    admin = await signed_in(client, clock)
    listed = (await client.get(f"{ADMIN}/leagues", params={"q": "Bad"})).json()
    assert listed["total"] == 1
    detail = (await client.get(f"{ADMIN}/leagues/{league['id']}")).json()
    assert detail["coordinators"][0]["email"] == organizer["email"]
    await step_up(client, admin)
    resp = await client.post(f"{ADMIN}/leagues/{league['id']}/remove", headers=admin.headers, json={"reason": "Abuse"})
    assert resp.status_code == 204
    assert (await client.get(f"{API}/leagues/{league['id']}")).status_code == 404
    assert "Abuse" in (await last_email(organizer["email"])).text


async def test_team_management(client: AsyncClient, clock: Clock):
    boss = await signed_in(client, clock)
    me = (await client.get(f"{ADMIN}/auth/session")).json()["admin"]
    await step_up(client, boss)
    invite = await client.post(
        f"{ADMIN}/admins",
        headers=boss.headers,
        json={"email": "helper@example.com", "full_name": "Helper", "role": "support"},
    )
    assert invite.status_code == 201, invite.text
    helper_id = invite.json()["member"]["id"]
    assert invite.json()["member"]["setup_pending"]
    assert "/setup#token=" in (await last_email("helper@example.com")).text
    duplicate = await client.post(
        f"{ADMIN}/admins",
        headers=boss.headers,
        json={"email": "HELPER@example.com", "full_name": "H", "role": "viewer"},
    )
    assert duplicate.status_code == 409

    # Nobody changes their own account here, and the last super admin can't be demoted or removed.
    own = await client.post(
        f"{ADMIN}/admins/{me['id']}/role", headers=boss.headers, json={"role": "viewer", "reason": "test"}
    )
    assert own.status_code == 403
    role = await client.post(
        f"{ADMIN}/admins/{helper_id}/role", headers=boss.headers, json={"role": "super_admin", "reason": "Promotion"}
    )
    assert role.json()["role"] == "super_admin"
    assert (await _audit("admin.role_changed")).details == {"before": "support", "after": "super_admin"}

    reset = await client.post(
        f"{ADMIN}/admins/{helper_id}/reset-sign-in", headers=boss.headers, json={"reason": "Lost phone"}
    )
    assert reset.status_code == 200
    token = setup_token(reset.json()["setup_url"])
    boss_csrf = boss.csrf
    helper = await complete_setup(client, clock, token, "helper@example.com")
    assert helper.recovery_codes

    deactivated = await client.post(
        f"{ADMIN}/admins/{helper_id}/deactivate", headers={"X-CSRF-Token": boss_csrf}, json={"reason": "Left"}
    )
    assert deactivated.status_code == 200 and not deactivated.json()["is_active"]
    members = (await client.get(f"{ADMIN}/admins")).json()
    assert {m["email"] for m in members} == {boss.email, "helper@example.com"}


async def test_last_super_admin_is_protected(client: AsyncClient, clock: Clock):
    from app.core.errors import Conflict
    from app.modules.admin.models import AdminAccount
    from app.modules.admin.team.service import _ensure_other_super_admin

    boss = await signed_in(client, clock)
    async with SessionFactory() as session:
        account = await session.scalar(select(AdminAccount).where(AdminAccount.email == boss.email))
        assert account is not None and account.role == AdminRole.SUPER_ADMIN
        with pytest.raises(Conflict):
            await _ensure_other_super_admin(session, account)


async def test_dashboard(client: AsyncClient, clock: Clock):
    venue = await setup_venue(client)
    player = await register(client)
    await client.post(
        f"{API}/bookings",
        headers=player["headers"],
        json={
            "field_id": venue["field"]["id"],
            "start_at": local_dt(next_weekday_date(), 18).isoformat(),
            "payment_method": "on_site",
        },
    )
    await signed_in(client, clock)
    resp = await client.get(f"{ADMIN}/dashboard", params={"days": 7})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["users"]["total"] == 2 and data["users"]["new"]["current"] == 2
    assert data["venues"]["visible"] == 1 and data["attention"]["venues_to_check"] == 1
    assert data["bookings"]["confirmed"]["current"] == 1
    assert data["bookings"]["booked_value_cents"]["current"] == 4000
    assert len(data["series"]) == 7 and data["series"][-1]["bookings"] == 1
    assert data["top_venues"][0]["name"] == "Arena Sports"
    assert (await client.get(f"{ADMIN}/dashboard", params={"days": 0})).status_code == 422
    async with SessionFactory() as session:
        assert await session.scalar(select(Company.reviewed_at)) is None
