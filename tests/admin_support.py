"""Helpers for admin console tests: create admins, sign in with real authenticator codes."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from httpx import AsyncClient

from app.core import rate_limit
from app.core.database import SessionFactory
from app.modules.admin.models import AdminRole
from app.modules.admin.security import totp
from app.modules.admin.team.service import create_admin

ADMIN = "/api/v1/admin"
PASSWORD = "correct horse battery staple"


class Clock:
    """Authenticator codes are single use per 30-second step; tests move the clock on instead of waiting."""

    def __init__(self) -> None:
        self.step = totp.current_step()

    def tick(self) -> int:
        self.step += 1
        return self.step


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[Clock]:
    c = Clock()
    monkeypatch.setattr(totp, "current_step", lambda now=None: c.step)
    yield c


@dataclass
class Admin:
    email: str
    secret: str
    clock: Clock
    csrf: str = ""
    recovery_codes: list[str] = field(default_factory=list)

    def code(self) -> str:
        return totp.code_at(self.secret, self.clock.tick())

    @property
    def headers(self) -> dict[str, str]:
        return {"X-CSRF-Token": self.csrf}


async def new_admin(
    client: AsyncClient, clock: Clock, role: AdminRole = AdminRole.SUPER_ADMIN, *, email: str | None = None
) -> Admin:
    """Create an admin and complete the setup link as the person would (password + authenticator)."""
    email = email or f"{role.value}-{clock.step}-{id(client) % 9999}@example.com"
    async with SessionFactory() as session:
        _, token = await create_admin(session, email=email, full_name="Ada Admin", role=role, created_by=None)
        await session.commit()
    return await complete_setup(client, clock, token, email)


async def complete_setup(client: AsyncClient, clock: Clock, token: str, email: str) -> Admin:
    start = await client.post(f"{ADMIN}/auth/setup/start", json={"token": token})
    assert start.status_code == 200, start.text
    secret = start.json()["totp_secret"]
    admin = Admin(email=email, secret=secret, clock=clock)
    done = await client.post(
        f"{ADMIN}/auth/setup/complete", json={"token": token, "password": PASSWORD, "code": admin.code()}
    )
    assert done.status_code == 200, done.text
    admin.recovery_codes = done.json()["recovery_codes"]
    await rate_limit.get_backend().reset()
    return admin


async def sign_in(client: AsyncClient, admin: Admin, *, code: str | None = None) -> dict[str, Any]:
    client.cookies.clear()
    resp = await client.post(f"{ADMIN}/auth/login", json={"email": admin.email, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    resp = await client.post(
        f"{ADMIN}/auth/verify",
        json={"challenge_token": resp.json()["challenge_token"], "code": code or admin.code()},
    )
    assert resp.status_code == 200, resp.text
    admin.csrf = resp.json()["csrf_token"]
    await rate_limit.get_backend().reset()
    return resp.json()


async def step_up(client: AsyncClient, admin: Admin) -> None:
    resp = await client.post(f"{ADMIN}/auth/step-up", headers=admin.headers, json={"code": admin.code()})
    assert resp.status_code == 200, resp.text


async def signed_in(client: AsyncClient, clock: Clock, role: AdminRole = AdminRole.SUPER_ADMIN) -> Admin:
    admin = await new_admin(client, clock, role)
    await sign_in(client, admin)
    return admin


def setup_token(url: str) -> str:
    match = re.search(r"#token=([A-Za-z0-9_\-]+)", url)
    assert match
    return match.group(1)
