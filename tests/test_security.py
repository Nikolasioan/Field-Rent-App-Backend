from httpx import AsyncClient

from tests.conftest import API, register


async def test_security_headers(client: AsyncClient):
    resp = await client.get(f"{API}/companies")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["cache-control"] == "no-store"
    assert "x-request-id" in resp.headers
    assert "access-control-allow-origin" not in resp.headers


async def test_oversized_body_rejected(client: AsyncClient):
    resp = await client.post(
        f"{API}/auth/login", content=b"x" * (11 * 1024 * 1024), headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 413


async def test_errors_have_consistent_shape_and_no_internals(client: AsyncClient):
    resp = await client.get(f"{API}/companies/not-a-uuid")
    assert resp.status_code == 422
    body = resp.json()
    assert body["error"]["code"] == "validation_error"
    assert "not-a-uuid" not in resp.text  # input is not echoed back
    assert (await client.get(f"{API}/nope")).json()["error"]["code"] == "not_found"


async def test_owner_endpoints_require_owner_role(client: AsyncClient):
    player = await register(client)
    assert (await client.get(f"{API}/owner/companies", headers=player["headers"])).status_code == 403
    assert (await client.get(f"{API}/owner/companies")).status_code == 401


async def test_pagination_is_bounded(client: AsyncClient):
    assert (await client.get(f"{API}/companies", params={"page_size": 1000})).status_code == 422


def test_production_refuses_to_run_without_rate_limits() -> None:
    import pytest
    from pydantic import ValidationError

    from app.core.config import Settings

    production = {
        "environment": "production",
        "jwt_secret": "x" * 48,
        "allowed_hosts": ["api.example.com"],
        "email_provider": "smtp",
        "smtp_host": "smtp.example.com",
        "redis_url": "redis://redis:6379/0",
        "admin_secret_key": "y" * 48,
        "admin_origin": "https://admin.example.com",
    }
    Settings(_env_file=None, **production)  # a valid production configuration
    with pytest.raises(ValidationError, match="RATE_LIMITS_ENABLED"):
        Settings(_env_file=None, **production, rate_limits_enabled=False)
