"""Admin console sign-in and the protections around every admin route."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.core.config import get_settings
from app.core.database import SessionFactory
from app.modules.admin import deps as admin_deps
from app.modules.admin.models import AdminAuditLog, AdminRole
from app.modules.admin.security import totp
from tests.admin_support import ADMIN, PASSWORD, Clock, new_admin, sign_in, signed_in, step_up
from tests.conftest import API, last_email, register

pytestmark = pytest.mark.usefixtures("clock")


async def _actions() -> list[str]:
    async with SessionFactory() as session:
        return list((await session.scalars(select(AdminAuditLog.action).order_by(AdminAuditLog.id))).all())


async def test_setup_sign_in_session_and_sign_out(client: AsyncClient, clock: Clock):
    admin = await new_admin(client, clock)
    assert len(admin.recovery_codes) == 10
    session = await sign_in(client, admin)
    assert session["admin"]["email"] == admin.email and "manage_admins" in session["permissions"]
    assert session["idle_timeout_seconds"] == 30 * 60
    cookie = next(iter(client.cookies.jar))
    assert cookie.name == "sportspot_admin" and cookie.has_nonstandard_attr("HttpOnly")
    assert (await last_email(admin.email)).subject == "SportSpot admin: new sign-in"

    me = await client.get(f"{ADMIN}/auth/session")
    assert me.status_code == 200 and me.json()["csrf_token"] == admin.csrf

    assert (await client.post(f"{ADMIN}/auth/logout", headers=admin.headers)).status_code == 204
    assert (await client.get(f"{ADMIN}/auth/session")).status_code == 401
    assert await _actions() == ["auth.setup_completed", "auth.login", "auth.logout"]


async def test_setup_link_works_once(client: AsyncClient, clock: Clock):
    from app.modules.admin.team.service import create_admin

    async with SessionFactory() as session:
        _, token = await create_admin(
            session, email="new@example.com", full_name="N", role=AdminRole.SUPPORT, created_by=None
        )
        await session.commit()
    secret = (await client.post(f"{ADMIN}/auth/setup/start", json={"token": token})).json()["totp_secret"]
    wrong = await client.post(
        f"{ADMIN}/auth/setup/complete", json={"token": token, "password": PASSWORD, "code": "000000"}
    )
    assert wrong.json()["error"]["code"] == "invalid_code"
    weak = await client.post(
        f"{ADMIN}/auth/setup/complete",
        json={"token": token, "password": "aaaaaaaaaaaaaa", "code": totp.code_at(secret, clock.tick())},
    )
    assert weak.json()["error"]["code"] == "weak_password"
    ok = await client.post(
        f"{ADMIN}/auth/setup/complete",
        json={"token": token, "password": PASSWORD, "code": totp.code_at(secret, clock.tick())},
    )
    assert ok.status_code == 200
    again = await client.post(f"{ADMIN}/auth/setup/start", json={"token": token})
    assert again.status_code == 422 and again.json()["error"]["code"] == "setup_link_invalid"


async def test_wrong_password_unknown_email_and_lockout(client: AsyncClient, clock: Clock):
    admin = await new_admin(client, clock)
    unknown = await client.post(f"{ADMIN}/auth/login", json={"email": "nobody@example.com", "password": PASSWORD})
    wrong = await client.post(f"{ADMIN}/auth/login", json={"email": admin.email, "password": "nope-nope-nope"})
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json() == wrong.json()  # same answer: no way to tell which emails are admins

    for _ in range(4):  # 5 wrong in a row in total
        await client.post(f"{ADMIN}/auth/login", json={"email": admin.email, "password": "nope-nope-nope"})
    locked = await client.post(f"{ADMIN}/auth/login", json={"email": admin.email, "password": PASSWORD})
    assert locked.status_code == 401 and locked.json() == wrong.json()
    actions = await _actions()
    assert actions.count("auth.login_failed") >= 6 and "auth.locked" in actions


async def test_login_is_rate_limited(client: AsyncClient, clock: Clock):
    statuses = [
        (await client.post(f"{ADMIN}/auth/login", json={"email": "a@example.com", "password": "x"})).status_code
        for _ in range(11)
    ]
    assert statuses[-1] == 429


async def test_codes_are_single_use_and_recovery_codes_work_once(client: AsyncClient, clock: Clock):
    admin = await new_admin(client, clock)
    code = admin.code()
    await sign_in(client, admin, code=code)
    # The same code again (replayed or shoulder-surfed) is refused.
    login = await client.post(f"{ADMIN}/auth/login", json={"email": admin.email, "password": PASSWORD})
    replay = await client.post(
        f"{ADMIN}/auth/verify", json={"challenge_token": login.json()["challenge_token"], "code": code}
    )
    assert replay.status_code == 401 and replay.json()["error"]["code"] == "invalid_code"

    recovery = admin.recovery_codes[0]
    session = await sign_in(client, admin, code=recovery.upper())
    assert session["recovery_codes_left"] == 9
    login = await client.post(f"{ADMIN}/auth/login", json={"email": admin.email, "password": PASSWORD})
    again = await client.post(
        f"{ADMIN}/auth/verify", json={"challenge_token": login.json()["challenge_token"], "code": recovery}
    )
    assert again.status_code == 401
    assert "auth.recovery_code_used" in await _actions()


async def test_challenge_expires_after_use(client: AsyncClient, clock: Clock):
    admin = await new_admin(client, clock)
    login = await client.post(f"{ADMIN}/auth/login", json={"email": admin.email, "password": PASSWORD})
    token = login.json()["challenge_token"]
    assert (await client.post(f"{ADMIN}/auth/verify", json={"challenge_token": token, "code": admin.code()})).is_success
    reuse = await client.post(f"{ADMIN}/auth/verify", json={"challenge_token": token, "code": admin.code()})
    assert reuse.json()["error"]["code"] == "challenge_expired"


async def test_app_tokens_never_open_the_console(client: AsyncClient, clock: Clock):
    player = await register(client)
    resp = await client.get(f"{ADMIN}/dashboard", headers=player["headers"])
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "not_signed_in"

    # ...and an admin session is not an app session.
    await signed_in(client, clock)
    assert (await client.get(f"{API}/me")).status_code == 401


async def test_legacy_admin_role_grants_nothing(client: AsyncClient):
    from sqlalchemy import update

    from app.modules.users.models import User
    from tests.conftest import setup_venue

    venue = await setup_venue(client)
    other = await register(client, "owner")
    async with SessionFactory() as session, session.begin():
        await session.execute(update(User).where(User.email == other["email"]).values(role="admin"))
    resp = await client.get(f"{API}/owner/companies/{venue['company']['id']}", headers=other["headers"])
    assert resp.status_code in (401, 403, 404)


async def test_unsafe_requests_need_csrf_token_and_the_console_origin(client: AsyncClient, clock: Clock):
    admin = await signed_in(client, clock)
    no_token = await client.post(f"{ADMIN}/auth/step-up", json={"code": admin.code()})
    assert no_token.status_code == 403 and no_token.json()["error"]["code"] == "bad_csrf_token"
    other_site = await client.post(
        f"{ADMIN}/auth/step-up",
        headers={**admin.headers, "Origin": "https://evil.example"},
        json={"code": admin.code()},
    )
    assert other_site.status_code == 403 and other_site.json()["error"]["code"] == "bad_origin"
    cross_site = await client.post(
        f"{ADMIN}/auth/step-up", headers={**admin.headers, "Sec-Fetch-Site": "cross-site"}, json={"code": admin.code()}
    )
    assert cross_site.status_code == 403
    ok = await client.post(
        f"{ADMIN}/auth/step-up",
        headers={**admin.headers, "Origin": get_settings().admin_origin, "Sec-Fetch-Site": "same-origin"},
        json={"code": admin.code()},
    )
    assert ok.status_code == 200


async def test_ip_allowlist_hides_the_admin_api(client: AsyncClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(get_settings(), "admin_ip_allowlist", ["10.0.0.0/8"])
    admin_deps._allowlist.cache_clear()
    resp = await client.post(f"{ADMIN}/auth/login", json={"email": "a@example.com", "password": "x"})
    assert resp.status_code == 404
    monkeypatch.setattr(get_settings(), "admin_ip_allowlist", ["127.0.0.1/32"])
    resp = await client.post(f"{ADMIN}/auth/login", json={"email": "a@example.com", "password": "x"})
    assert resp.status_code == 401


async def test_idle_sessions_end(client: AsyncClient, clock: Clock):
    from datetime import timedelta

    from sqlalchemy import update

    from app.modules.admin.models import AdminSession

    await signed_in(client, clock)
    async with SessionFactory() as session, session.begin():
        await session.execute(
            update(AdminSession).values(last_seen_at=AdminSession.last_seen_at - timedelta(minutes=31))
        )
    resp = await client.get(f"{ADMIN}/auth/session")
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "session_expired"


async def test_sensitive_actions_need_a_fresh_code(client: AsyncClient, clock: Clock):
    admin = await signed_in(client, clock)
    player = await register(client)
    url = f"{ADMIN}/users/{player['user']['id']}/suspend"
    first = await client.post(url, headers=admin.headers, json={"reason": "Spam bookings"})
    assert first.status_code == 403 and first.json()["error"]["code"] == "step_up_required"
    wrong = await client.post(f"{ADMIN}/auth/step-up", headers=admin.headers, json={"code": "123456"})
    assert wrong.status_code == 401
    await step_up(client, admin)
    assert (await client.post(url, headers=admin.headers, json={"reason": "Spam bookings"})).status_code == 200


async def test_roles(client: AsyncClient, clock: Clock):
    viewer = await signed_in(client, clock, AdminRole.VIEWER)
    assert (await client.get(f"{ADMIN}/dashboard")).status_code == 200
    assert (await client.get(f"{ADMIN}/audit")).status_code == 403
    player = await register(client)
    await step_up(client, viewer)
    resp = await client.post(
        f"{ADMIN}/users/{player['user']['id']}/suspend", headers=viewer.headers, json={"reason": "Spam"}
    )
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "missing_permission"

    await signed_in(client, clock, AdminRole.SUPPORT)
    assert (await client.get(f"{ADMIN}/audit")).status_code == 200
    assert (await client.get(f"{ADMIN}/admins")).status_code == 403


async def test_unknown_query_parameters_and_fields_are_refused(client: AsyncClient, clock: Clock):
    admin = await signed_in(client, clock)
    assert (await client.get(f"{ADMIN}/users", params={"is_admin": "true"})).status_code == 422
    await step_up(client, admin)
    player = await register(client)
    resp = await client.post(
        f"{ADMIN}/users/{player['user']['id']}/suspend",
        headers=admin.headers,
        json={"reason": "Spam", "suspended_at": "2020-01-01T00:00:00Z"},
    )
    assert resp.status_code == 422


async def test_audit_log_is_append_only(client: AsyncClient, clock: Clock):
    await new_admin(client, clock)
    async with SessionFactory() as session:
        with pytest.raises(DBAPIError, match="append-only"):
            await session.execute(text("UPDATE admin_audit_log SET reason = 'edited'"))
    async with SessionFactory() as session:
        with pytest.raises(DBAPIError, match="append-only"):
            await session.execute(text("DELETE FROM admin_audit_log"))


async def test_own_account(client: AsyncClient, clock: Clock):
    admin = await signed_in(client, clock)
    sessions = (await client.get(f"{ADMIN}/account/sessions")).json()
    assert len(sessions) == 1 and sessions[0]["is_current"]

    bad = await client.post(
        f"{ADMIN}/account/password",
        headers=admin.headers,
        json={"current_password": "wrong-password", "new_password": "another long passphrase"},
    )
    assert bad.status_code == 401
    ok = await client.post(
        f"{ADMIN}/account/password",
        headers=admin.headers,
        json={"current_password": PASSWORD, "new_password": "another long passphrase"},
    )
    assert ok.status_code == 204

    assert (await client.post(f"{ADMIN}/account/recovery-codes", headers=admin.headers)).status_code == 403
    await step_up(client, admin)
    codes = (await client.post(f"{ADMIN}/account/recovery-codes", headers=admin.headers)).json()["recovery_codes"]
    assert len(codes) == 10 and set(codes).isdisjoint(admin.recovery_codes)
