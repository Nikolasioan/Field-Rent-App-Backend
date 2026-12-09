from unittest.mock import patch

import jwt
from httpx import AsyncClient

from tests.conftest import API, register


async def test_register_login_me(client: AsyncClient):
    user = await register(client, email="Maria@Example.com")
    assert user["user"]["email"] == "maria@example.com"
    assert user["user"]["role"] == "player"

    resp = await client.post(f"{API}/auth/login", json={"email": "MARIA@example.com", "password": "Secret123"})
    assert resp.status_code == 200
    me = await client.get(f"{API}/me", headers={"Authorization": f"Bearer {resp.json()['access_token']}"})
    assert me.status_code == 200 and me.json()["email"] == "maria@example.com"


async def test_cannot_register_admin_or_send_unknown_fields(client: AsyncClient):
    base = {"email": "x@example.com", "password": "Secret123", "full_name": "X", "accept_terms": True}
    assert (await client.post(f"{API}/auth/register", json={**base, "account_type": "admin"})).status_code == 422
    resp = await client.post(f"{API}/auth/register", json={**base, "role": "admin"})
    assert resp.status_code == 422  # extra fields are rejected, no mass assignment


async def test_weak_password_and_duplicate_email(client: AsyncClient):
    resp = await client.post(
        f"{API}/auth/register",
        json={"email": "a@example.com", "password": "password", "full_name": "A", "accept_terms": True},
    )
    assert resp.status_code == 422
    await register(client, email="dup@example.com")
    resp = await client.post(
        f"{API}/auth/register",
        json={"email": "dup@example.com", "password": "Secret123", "full_name": "A", "accept_terms": True},
    )
    assert resp.status_code == 409


async def test_wrong_password_gives_generic_error(client: AsyncClient):
    await register(client, email="b@example.com")
    for email in ("b@example.com", "nobody@example.com"):
        resp = await client.post(f"{API}/auth/login", json={"email": email, "password": "Wrong1234"})
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "invalid_credentials"


async def test_refresh_rotation_and_reuse_detection(client: AsyncClient):
    user = await register(client)
    first = user["refresh_token"]
    resp = await client.post(f"{API}/auth/refresh", json={"refresh_token": first})
    assert resp.status_code == 200
    second = resp.json()["refresh_token"]
    assert second != first

    # Replaying the old token revokes the whole family, including the newer token.
    assert (await client.post(f"{API}/auth/refresh", json={"refresh_token": first})).status_code == 401
    assert (await client.post(f"{API}/auth/refresh", json={"refresh_token": second})).status_code == 401


async def test_logout_revokes_refresh_token(client: AsyncClient):
    user = await register(client)
    resp = await client.post(f"{API}/auth/logout", json={"refresh_token": user["refresh_token"]})
    assert resp.status_code == 204
    assert (await client.post(f"{API}/auth/refresh", json={"refresh_token": user["refresh_token"]})).status_code == 401


async def test_password_change_invalidates_existing_tokens(client: AsyncClient):
    user = await register(client)
    resp = await client.post(
        f"{API}/me/password",
        headers=user["headers"],
        json={"current_password": "Secret123", "new_password": "NewSecret456"},
    )
    assert resp.status_code == 200
    assert (await client.get(f"{API}/me", headers=user["headers"])).status_code == 401
    # This device gets a fresh session; the old refresh token is dead.
    fresh = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    assert (await client.get(f"{API}/me", headers=fresh)).status_code == 200
    assert (await client.post(f"{API}/auth/refresh", json={"refresh_token": user["refresh_token"]})).status_code == 401


async def test_forged_tokens_are_rejected(client: AsyncClient):
    user = await register(client)
    claims = jwt.decode(user["access_token"], options={"verify_signature": False})
    claims["role"] = "admin"
    for token in (
        jwt.encode(claims, "wrong-secret-wrong-secret-wrong-secret", algorithm="HS256"),
        jwt.encode(claims, None, algorithm="none") if hasattr(jwt, "encode") else "x",
        "garbage",
    ):
        resp = await client.get(f"{API}/me", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 401


async def test_password_reset_flow(client: AsyncClient):
    await register(client, email="reset@example.com")
    with patch("app.modules.auth.codes.generate_numeric_code", return_value="123456"):
        resp = await client.post(f"{API}/auth/password/forgot", json={"email": "reset@example.com"})
    assert resp.status_code == 202
    # Unknown emails get the same answer
    resp = await client.post(f"{API}/auth/password/forgot", json={"email": "ghost@example.com"})
    assert resp.status_code == 202

    bad = {"email": "reset@example.com", "code": "000000", "new_password": "Another123"}
    assert (await client.post(f"{API}/auth/password/reset", json=bad)).status_code == 422
    good = {**bad, "code": "123456"}
    resp = await client.post(f"{API}/auth/password/reset", json=good)
    assert resp.status_code == 200 and resp.json()["user"]["email"] == "reset@example.com"
    assert (await client.post(f"{API}/auth/password/reset", json=good)).status_code == 422  # single use
    resp = await client.post(f"{API}/auth/login", json={"email": "reset@example.com", "password": "Another123"})
    assert resp.status_code == 200


async def test_reset_code_locks_after_too_many_attempts(client: AsyncClient):
    await register(client, email="lock@example.com")
    with patch("app.modules.auth.codes.generate_numeric_code", return_value="654321"):
        await client.post(f"{API}/auth/password/forgot", json={"email": "lock@example.com"})
    for _ in range(5):
        await client.post(
            f"{API}/auth/password/reset",
            json={"email": "lock@example.com", "code": "111111", "new_password": "Another123"},
        )
    resp = await client.post(
        f"{API}/auth/password/reset",
        json={"email": "lock@example.com", "code": "654321", "new_password": "Another123"},
    )
    assert resp.status_code == 422


async def test_login_is_rate_limited(client: AsyncClient):
    await register(client, email="rl@example.com")
    codes = [
        (await client.post(f"{API}/auth/login", json={"email": "rl@example.com", "password": "Wrong1234"})).status_code
        for _ in range(12)
    ]
    assert codes[-1] == 429


async def test_delete_account(client: AsyncClient):
    user = await register(client, email="bye@example.com")
    resp = await client.post(f"{API}/me/delete", headers=user["headers"], json={"password": "Secret123"})
    assert resp.status_code == 204
    resp = await client.post(f"{API}/auth/login", json={"email": "bye@example.com", "password": "Secret123"})
    assert resp.status_code == 401
