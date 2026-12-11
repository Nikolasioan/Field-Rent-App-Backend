import os
import tempfile

# Configure the app for tests *before* it is imported.
os.environ.update(
    ENVIRONMENT="test",
    DATABASE_URL=os.environ.get(
        "TEST_DATABASE_URL", "postgresql+asyncpg://sportspot:sportspot@localhost:5432/sportspot_test"
    ),
    REDIS_URL="",
    RATE_LIMITS_ENABLED="true",  # tests check the limits, whatever a local .env says
    MEDIA_ROOT=tempfile.mkdtemp(prefix="sportspot-media-"),
    STRIPE_PUBLISHABLE_KEY="pk_test_dummy",
    LOG_LEVEL="WARNING",
    JWT_SECRET="test-secret-that-is-long-enough-for-hs256-0123456789",
    EMAIL_PROVIDER="memory",
    EMAIL_CODE_RESEND_SECONDS="0",
    GOOGLE_CLIENT_IDS='["test-client.apps.googleusercontent.com"]',
    FACEBOOK_APP_ID="1234567890",
    FACEBOOK_APP_SECRET="facebook-test-secret",
    PUSH_PROVIDER="memory",
)

import itertools
import uuid
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.core import rate_limit
from app.core.after_commit import wait_for_after_commit_tasks
from app.core.database import engine
from app.core.email import MemoryProvider, get_email_provider, wait_for_pending_emails
from app.db.models import Base
from app.main import app
from app.modules.notifications.push import MemoryProvider as PushMemoryProvider
from app.modules.notifications.push import get_push_provider
from app.modules.payments import gateway as gateway_module
from app.modules.payments.gateway import IntentResult, WebhookEvent

API = "/api/v1"
TZ = ZoneInfo("Europe/Athens")


class FakeGateway:
    def __init__(self) -> None:
        self.counter = itertools.count(1)
        self.intents: dict[str, dict[str, Any]] = {}
        self.refunds: list[tuple[str, int | None]] = []
        self.canceled: list[str] = []

    async def create_payment_intent(self, **kwargs: Any) -> IntentResult:
        intent_id = f"pi_{next(self.counter)}"
        self.intents[intent_id] = kwargs
        return IntentResult(id=intent_id, client_secret=f"{intent_id}_secret")

    async def get_client_secret(self, intent_id: str) -> str:
        return f"{intent_id}_secret"

    async def cancel_payment_intent(self, intent_id: str) -> None:
        self.canceled.append(intent_id)

    async def refund(self, intent_id: str, amount_cents: int | None, idempotency_key: str) -> None:
        self.refunds.append((intent_id, amount_cents))

    def parse_webhook(self, payload: bytes, signature: str | None) -> WebhookEvent:
        import json

        from app.core.errors import ValidationFailed

        if signature != "valid":
            raise ValidationFailed("Invalid signature", code="invalid_signature")
        body = json.loads(payload)
        return WebhookEvent(id=body["id"], type=body["type"], data=body["data"]["object"])

    async def create_connected_account(self, **kwargs: Any) -> str:
        return "acct_test"

    async def create_onboarding_link(self, account_id: str, refresh_url: str, return_url: str) -> str:
        return "https://connect.stripe.com/setup/test"

    async def get_account_charges_enabled(self, account_id: str) -> bool:
        return True


@pytest.fixture(scope="session", autouse=True)
async def _schema() -> AsyncIterator[None]:
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS btree_gist"))
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


@pytest.fixture(autouse=True)
async def _clean() -> AsyncIterator[None]:
    yield
    await wait_for_after_commit_tasks()
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} CASCADE"))
    await rate_limit.get_backend().reset()
    mailbox().outbox.clear()
    pushes().sent.clear()


def pushes() -> PushMemoryProvider:
    provider = get_push_provider()
    assert isinstance(provider, PushMemoryProvider)
    return provider


def mailbox() -> MemoryProvider:
    provider = get_email_provider()
    assert isinstance(provider, MemoryProvider)
    return provider


async def last_email(to: str) -> Any:
    """The most recent email sent to an address (after the request's transaction committed)."""
    await wait_for_pending_emails()
    messages = [m for m in mailbox().outbox if m.to == to.lower()]
    assert messages, f"no email sent to {to}"
    return messages[-1]


async def last_code(to: str) -> str:
    import re

    match = re.search(r"\b(\d{6})\b", (await last_email(to)).text)
    assert match, "no code in email"
    return match.group(1)


@pytest.fixture
def gateway() -> AsyncIterator[FakeGateway]:
    fake = FakeGateway()
    gateway_module.set_payment_gateway(fake)
    yield fake  # type: ignore[misc]
    gateway_module.set_payment_gateway(None)


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


_emails = itertools.count(1)


async def register(
    client: AsyncClient, account_type: str = "player", *, verified: bool = True, **extra: Any
) -> dict[str, Any]:
    """Create an account. By default its email is confirmed too, like most users' accounts."""
    email = extra.pop("email", f"user{next(_emails)}-{uuid.uuid4().hex[:6]}@example.com")
    resp = await client.post(
        f"{API}/auth/register",
        json={
            "email": email,
            "password": "Secret123",
            "full_name": "Test User",
            "account_type": account_type,
            "accept_terms": True,
            **extra,
        },
    )
    assert resp.status_code == 201, resp.text
    await rate_limit.get_backend().reset()  # helpers shouldn't consume the per-IP signup budget
    data = resp.json()
    data["headers"] = {"Authorization": f"Bearer {data['access_token']}"}
    data["email"] = email
    if verified:
        resp = await client.post(
            f"{API}/auth/email/verify", headers=data["headers"], json={"code": await last_code(email)}
        )
        assert resp.status_code == 200, resp.text
        data["user"] = resp.json()
        await rate_limit.get_backend().reset()
    return data


def next_weekday_date(days_ahead: int = 2) -> date:
    return datetime.now(TZ).date() + timedelta(days=days_ahead)


def local_dt(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)


async def setup_venue(client: AsyncClient, *, online: bool = False, price: int = 4000) -> dict[str, Any]:
    """Owner + company + football field open every day 08:00-23:00 in 60' slots."""
    owner = await register(client, "owner")
    h = owner["headers"]
    resp = await client.post(
        f"{API}/owner/companies",
        headers=h,
        json={
            "name": "Arena Sports",
            "phone": "+30 210 1234567",
            "address": "Main St 1",
            "city": "Athens",
            "latitude": 37.98,
            "longitude": 23.72,
            "amenities": ["parking", "showers"],
            "allow_online_payment": online,
        },
    )
    assert resp.status_code == 201, resp.text
    company = resp.json()
    resp = await client.post(
        f"{API}/owner/companies/{company['id']}/fields",
        headers=h,
        json={"name": "Pitch 1", "sport": "football", "base_price_cents": price, "players_per_side": 5},
    )
    assert resp.status_code == 201, resp.text
    field = resp.json()
    resp = await client.post(
        f"{API}/owner/fields/{field['id']}/rules",
        headers=h,
        json={"weekdays": [1, 2, 3, 4, 5, 6, 7], "start_time": "08:00", "end_time": "23:00", "slot_minutes": 60},
    )
    assert resp.status_code == 201, resp.text
    return {"owner": owner, "company": company, "field": field, "h": h}


from tests.admin_support import clock  # noqa: E402, F401  (admin console tests: controllable authenticator clock)
