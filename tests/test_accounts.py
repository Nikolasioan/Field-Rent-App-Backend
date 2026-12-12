"""Social sign-in, email verification, account security and devices."""

import json
import time
from collections.abc import Iterator
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import AsyncClient

from app.modules.auth.models import AuthProvider
from app.modules.auth.providers import (
    InvalidProviderToken,
    ProviderProfile,
    get_limited_login_verifier,
    set_limited_login_verifier,
    set_verifier,
)
from app.modules.auth.providers.facebook import LIMITED_LOGIN_JWKS_URL, FacebookLimitedLoginVerifier, FacebookVerifier
from app.modules.auth.providers.google import GoogleVerifier
from app.modules.auth.providers.jwks import JwksCache
from tests.conftest import API, last_code, last_email, mailbox, register, setup_venue

GOOGLE_TOKEN = "google-token-" + "x" * 20
FACEBOOK_TOKEN = "facebook-token-" + "x" * 20


class FakeVerifier:
    """Stands in for Google/Facebook: maps a token to the profile the provider would confirm."""

    def __init__(self, provider: AuthProvider) -> None:
        self.provider = provider
        self.profiles: dict[str, ProviderProfile] = {}

    def add(self, token: str, subject: str, email: str | None, name: str = "Nikos Papas") -> None:
        self.profiles[token] = ProviderProfile(
            provider=self.provider, subject=subject, email=email, email_verified=email is not None, name=name
        )

    async def verify(self, token: str) -> ProviderProfile:
        if token not in self.profiles:
            raise InvalidProviderToken()
        return self.profiles[token]


@pytest.fixture
def google() -> Iterator[FakeVerifier]:
    fake = FakeVerifier(AuthProvider.GOOGLE)
    set_verifier(AuthProvider.GOOGLE, fake)
    yield fake
    set_verifier(AuthProvider.GOOGLE, None)


@pytest.fixture
def facebook() -> Iterator[FakeVerifier]:
    fake = FakeVerifier(AuthProvider.FACEBOOK)
    set_verifier(AuthProvider.FACEBOOK, fake)
    yield fake
    set_verifier(AuthProvider.FACEBOOK, None)


def bearer(tokens: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


# --- Email verification -----------------------------------------------------------------------


async def test_new_accounts_must_confirm_email_before_booking(client: AsyncClient):
    venue = await setup_venue(client)
    player = await register(client, verified=False, email="new@example.com")
    assert player["user"]["email_verified"] is False
    assert "Confirm your SportSpot email" in (await last_email("new@example.com")).subject

    resp = await client.post(
        f"{API}/bookings",
        headers=player["headers"],
        json={"field_id": venue["field"]["id"], "start_at": "2030-01-01T10:00:00Z", "slot_count": 1},
    )
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "email_not_verified"

    wrong = await client.post(f"{API}/auth/email/verify", headers=player["headers"], json={"code": "000000"})
    assert wrong.status_code == 422
    code = await last_code("new@example.com")
    resp = await client.post(f"{API}/auth/email/verify", headers=player["headers"], json={"code": code})
    assert resp.status_code == 200 and resp.json()["email_verified"] is True


async def test_resend_replaces_the_previous_code(client: AsyncClient):
    player = await register(client, verified=False, email="resend@example.com")
    first = await last_code("resend@example.com")
    assert (await client.post(f"{API}/auth/email/verify/resend", headers=player["headers"])).status_code == 202
    second = await last_code("resend@example.com")
    if first != second:
        old = await client.post(f"{API}/auth/email/verify", headers=player["headers"], json={"code": first})
        assert old.status_code == 422
    ok = await client.post(f"{API}/auth/email/verify", headers=player["headers"], json={"code": second})
    assert ok.status_code == 200


async def test_emails_follow_the_app_language_and_are_html(client: AsyncClient):
    resp = await client.post(
        f"{API}/auth/register",
        headers={"Accept-Language": "el-GR,el;q=0.9,en;q=0.8"},
        json={
            "email": "greek@example.com",
            "password": "Secret123",
            "full_name": "<b>Γιώργος</b> Π",
            "accept_terms": True,
        },
    )
    assert resp.status_code == 201
    email = await last_email("greek@example.com")
    assert "Επιβεβαίωσε" in email.subject
    assert email.html and "<b>Γ" not in email.html and "&lt;b&gt;Γ" in email.html  # names are escaped
    assert not any(ch.isdigit() for ch in email.subject)  # codes never in subjects


# --- Google -----------------------------------------------------------------------------------


async def test_google_creates_a_verified_account_without_password(client: AsyncClient, google: FakeVerifier):
    google.add(GOOGLE_TOKEN, "g-1", "nikos@gmail.com")
    resp = await client.post(
        f"{API}/auth/google", json={"id_token": GOOGLE_TOKEN, "accept_terms": True, "account_type": "owner"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["is_new_user"] is True
    assert body["user"] | {} == body["user"]
    assert body["user"]["email_verified"] is True
    assert body["user"]["has_password"] is False
    assert body["user"]["providers"] == ["google"]
    assert body["user"]["role"] == "owner"

    again = await client.post(f"{API}/auth/google", json={"id_token": GOOGLE_TOKEN, "accept_terms": True})
    assert again.status_code == 200 and again.json()["is_new_user"] is False
    assert again.json()["user"]["id"] == body["user"]["id"]
    # No password, so password login never works for this account.
    login = await client.post(f"{API}/auth/login", json={"email": "nikos@gmail.com", "password": "Secret123"})
    assert login.status_code == 401


async def test_google_links_to_existing_verified_account(client: AsyncClient, google: FakeVerifier):
    user = await register(client, email="maria@gmail.com")
    google.add(GOOGLE_TOKEN, "g-2", "maria@gmail.com")
    resp = await client.post(f"{API}/auth/google", json={"id_token": GOOGLE_TOKEN, "accept_terms": True})
    assert resp.status_code == 200
    assert resp.json()["user"]["id"] == user["user"]["id"]
    assert resp.json()["user"]["providers"] == ["google"]
    assert resp.json()["user"]["has_password"] is True
    assert "Google connected" in (await last_email("maria@gmail.com")).subject


async def test_google_takes_over_unverified_squatted_account(client: AsyncClient, google: FakeVerifier):
    """Someone registers the victim's address first; the victim then signs in with Google."""
    attacker = await register(client, verified=False, email="victim@gmail.com")
    google.add(GOOGLE_TOKEN, "g-3", "victim@gmail.com")
    resp = await client.post(f"{API}/auth/google", json={"id_token": GOOGLE_TOKEN, "accept_terms": True})
    assert resp.status_code == 200
    assert resp.json()["user"]["has_password"] is False
    # The squatter's password and sessions no longer work.
    login = await client.post(f"{API}/auth/login", json={"email": "victim@gmail.com", "password": "Secret123"})
    assert login.status_code == 401
    assert (await client.get(f"{API}/me", headers=attacker["headers"])).status_code == 401


async def test_invalid_provider_tokens_are_rejected(client: AsyncClient, google: FakeVerifier):
    resp = await client.post(f"{API}/auth/google", json={"id_token": "forged-token-" + "y" * 20})
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "invalid_provider_token"
    # Clients can't choose a role or smuggle profile data.
    resp = await client.post(
        f"{API}/auth/google", json={"id_token": GOOGLE_TOKEN, "accept_terms": True, "account_type": "admin"}
    )
    assert resp.status_code == 422
    resp = await client.post(
        f"{API}/auth/google", json={"id_token": GOOGLE_TOKEN, "accept_terms": True, "email": "x@example.com"}
    )
    assert resp.status_code == 422


# --- Facebook ---------------------------------------------------------------------------------


async def test_facebook_sign_up_and_collision(client: AsyncClient, facebook: FakeVerifier):
    facebook.add(FACEBOOK_TOKEN, "fb-1", "eleni@example.com", name="Eleni")
    resp = await client.post(f"{API}/auth/facebook", json={"access_token": FACEBOOK_TOKEN, "accept_terms": True})
    assert resp.status_code == 200 and resp.json()["user"]["full_name"] == "Eleni"

    await register(client, email="kostas@example.com")
    other = FACEBOOK_TOKEN + "2"
    facebook.add(other, "fb-2", "kostas@example.com")
    resp = await client.post(f"{API}/auth/facebook", json={"access_token": other, "accept_terms": True})
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "account_exists"


async def test_facebook_without_email_is_refused(client: AsyncClient, facebook: FakeVerifier):
    facebook.add(FACEBOOK_TOKEN, "fb-3", None)
    resp = await client.post(f"{API}/auth/facebook", json={"access_token": FACEBOOK_TOKEN, "accept_terms": True})
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "provider_email_missing"


# --- Linking ----------------------------------------------------------------------------------


async def test_link_and_unlink_providers(client: AsyncClient, google: FakeVerifier, facebook: FakeVerifier):
    facebook.add(FACEBOOK_TOKEN, "fb-9", "anna@example.com")
    tokens = (
        await client.post(f"{API}/auth/facebook", json={"access_token": FACEBOOK_TOKEN, "accept_terms": True})
    ).json()
    h = bearer(tokens)

    # The only way in can't be removed.
    resp = await client.delete(f"{API}/me/identities/facebook", headers=h)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "last_sign_in_method"

    google.add(GOOGLE_TOKEN, "g-9", "anna.other@gmail.com")
    resp = await client.post(f"{API}/me/identities/google", headers=h, json={"id_token": GOOGLE_TOKEN})
    assert resp.status_code == 200 and resp.json()["providers"] == ["facebook", "google"]
    resp = await client.delete(f"{API}/me/identities/facebook", headers=h)
    assert resp.status_code == 200 and resp.json()["providers"] == ["google"]

    # A Google account can belong to one SportSpot account only.
    someone = await register(client)
    resp = await client.post(f"{API}/me/identities/google", headers=someone["headers"], json={"id_token": GOOGLE_TOKEN})
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "identity_in_use"


async def test_social_account_can_add_a_password(client: AsyncClient, google: FakeVerifier):
    google.add(GOOGLE_TOKEN, "g-4", "pw@gmail.com")
    tokens = (await client.post(f"{API}/auth/google", json={"id_token": GOOGLE_TOKEN, "accept_terms": True})).json()
    resp = await client.post(f"{API}/me/password", headers=bearer(tokens), json={"new_password": "Secret123"})
    assert resp.status_code == 200 and resp.json()["user"]["has_password"] is True
    login = await client.post(f"{API}/auth/login", json={"email": "pw@gmail.com", "password": "Secret123"})
    assert login.status_code == 200
    # Once there is a password, changing it requires the current one.
    resp = await client.post(f"{API}/me/password", headers=bearer(login.json()), json={"new_password": "Other1234"})
    assert resp.status_code == 401


# --- Devices ----------------------------------------------------------------------------------


async def test_sessions_can_be_listed_and_signed_out_immediately(client: AsyncClient):
    await register(client, email="devices@example.com", device_name="Pixel 9")
    phone = await client.post(
        f"{API}/auth/login", json={"email": "devices@example.com", "password": "Secret123", "device_name": "Tablet"}
    )
    tablet = phone.json()
    laptop = (
        await client.post(f"{API}/auth/login", json={"email": "devices@example.com", "password": "Secret123"})
    ).json()

    sessions = (await client.get(f"{API}/me/sessions", headers=bearer(tablet))).json()
    assert len(sessions) == 3
    assert [s["current"] for s in sessions].count(True) == 1
    current = next(s for s in sessions if s["current"])
    assert current["device_name"] == "Tablet" and current["auth_method"] == "password"

    other = next(s for s in sessions if s["id"] != current["id"] and s["device_name"] is None)
    assert (await client.delete(f"{API}/me/sessions/{other['id']}", headers=bearer(tablet))).status_code == 204
    # The signed-out device's access token stops working right away, not when it expires.
    assert (await client.get(f"{API}/me", headers=bearer(laptop))).status_code == 401

    resp = await client.post(f"{API}/me/sessions/revoke-others", headers=bearer(tablet))
    assert resp.status_code == 200 and resp.json()["revoked"] == 1
    assert len((await client.get(f"{API}/me/sessions", headers=bearer(tablet))).json()) == 1

    # Nobody can end someone else's session.
    stranger = await register(client)
    resp = await client.delete(f"{API}/me/sessions/{current['id']}", headers=stranger["headers"])
    assert resp.status_code == 404


async def test_logout_ends_access_token_too(client: AsyncClient):
    user = await register(client)
    await client.post(f"{API}/auth/logout", json={"refresh_token": user["refresh_token"]})
    assert (await client.get(f"{API}/me", headers=user["headers"])).status_code == 401


# --- Email change and deletion ----------------------------------------------------------------


async def test_change_email(client: AsyncClient):
    user = await register(client, email="old@example.com")
    taken = await register(client, email="taken@example.com")
    resp = await client.post(
        f"{API}/me/email", headers=user["headers"], json={"new_email": "taken@example.com", "password": "Secret123"}
    )
    assert resp.status_code == 409
    resp = await client.post(
        f"{API}/me/email", headers=user["headers"], json={"new_email": "new@example.com", "password": "Wrong1234"}
    )
    assert resp.status_code == 401
    resp = await client.post(
        f"{API}/me/email", headers=user["headers"], json={"new_email": "New@Example.com", "password": "Secret123"}
    )
    assert resp.status_code == 202
    code = await last_code("new@example.com")
    resp = await client.post(f"{API}/me/email/confirm", headers=user["headers"], json={"code": code})
    assert resp.status_code == 200 and resp.json()["email"] == "new@example.com"
    assert "email was changed" in (await last_email("old@example.com")).subject
    assert taken  # unchanged


async def test_social_only_account_deletes_with_emailed_code(client: AsyncClient, google: FakeVerifier):
    google.add(GOOGLE_TOKEN, "g-5", "leave@gmail.com")
    tokens = (await client.post(f"{API}/auth/google", json={"id_token": GOOGLE_TOKEN, "accept_terms": True})).json()
    h = bearer(tokens)
    resp = await client.post(f"{API}/me/delete", headers=h, json={})
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "code_required"
    assert (await client.post(f"{API}/me/delete/code", headers=h)).status_code == 202
    code = await last_code("leave@gmail.com")
    assert (await client.post(f"{API}/me/delete", headers=h, json={"code": code})).status_code == 204
    # The Google account is free again and creates a brand new account.
    resp = await client.post(f"{API}/auth/google", json={"id_token": GOOGLE_TOKEN, "accept_terms": True})
    assert resp.status_code == 200 and resp.json()["is_new_user"] is True
    assert resp.json()["user"]["id"] != tokens["user"]["id"]


# --- Real verifiers (no network) ----------------------------------------------------------------


class _StaticKeys:
    def __init__(self, key: Any) -> None:
        self.key = key

    async def get(self, kid: str) -> Any:
        if kid != "test-kid":
            raise InvalidProviderToken()
        return self.key


def _google_token(private_key: Any, **overrides: Any) -> str:
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": "test-client.apps.googleusercontent.com",
        "sub": "1234567890",
        "email": "Real@Gmail.com",
        "email_verified": True,
        "name": "Real Person",
        "iat": now,
        "exp": now + 600,
        **overrides,
    }
    return jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": "test-kid"})


async def test_google_verifier_checks_signature_audience_issuer_and_expiry():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    verifier = GoogleVerifier(keys=_StaticKeys(key.public_key()))  # type: ignore[arg-type]

    profile = await verifier.verify(_google_token(key))
    assert profile.subject == "1234567890" and profile.email == "real@gmail.com" and profile.email_verified

    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    bad_tokens = [
        _google_token(other_key),  # not signed by Google
        _google_token(key, aud="someone-elses-app.apps.googleusercontent.com"),
        _google_token(key, iss="https://evil.example.com"),
        _google_token(key, exp=int(time.time()) - 3600),
        jwt.encode({"sub": "1"}, "s" * 32, algorithm="HS256", headers={"kid": "test-kid"}),  # alg confusion
    ]
    for token in bad_tokens:
        with pytest.raises(InvalidProviderToken):
            await verifier.verify(token)

    unverified = await verifier.verify(_google_token(key, email_verified=False))
    assert unverified.email is None


def _facebook_transport(app_id: str, user_id: str, me_id: str) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/debug_token"):
            assert request.url.params["access_token"] == "1234567890|facebook-test-secret"
            valid = request.url.params["input_token"] == FACEBOOK_TOKEN
            return httpx.Response(200, json={"data": {"is_valid": valid, "app_id": app_id, "user_id": user_id}})
        assert request.url.params["appsecret_proof"]  # every Graph call is bound to our app secret
        return httpx.Response(200, content=json.dumps({"id": me_id, "name": "FB User", "email": "fb@example.com"}))

    return httpx.MockTransport(handler)


async def test_facebook_verifier_requires_a_token_issued_to_our_app():
    good = FacebookVerifier(transport=_facebook_transport("1234567890", "42", "42"))
    profile = await good.verify(FACEBOOK_TOKEN)
    assert profile.subject == "42" and profile.email == "fb@example.com"

    for verifier, token in (
        (good, FACEBOOK_TOKEN + "-expired"),
        (FacebookVerifier(transport=_facebook_transport("999", "42", "42")), FACEBOOK_TOKEN),  # other app
        (FacebookVerifier(transport=_facebook_transport("1234567890", "42", "43")), FACEBOOK_TOKEN),  # mismatch
    ):
        with pytest.raises(InvalidProviderToken):
            await verifier.verify(token)


# --- Facebook Limited Login (iOS) ---------------------------------------------------------------


def _limited_login_token(private_key: Any, kid: str = "fb-kid", **overrides: Any) -> str:
    now = int(time.time())
    claims = {
        "iss": "https://www.facebook.com",
        "aud": "1234567890",
        "sub": "42",
        "email": "FB@Example.com",
        "name": "FB User",
        "nonce": "app-nonce",
        "iat": now,
        "exp": now + 600,
        **overrides,
    }
    return jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": kid})


@pytest.fixture
def limited_login() -> Iterator[tuple[Any, list[str]]]:
    """Facebook's JWKS endpoint, served locally with our own RSA key. Yields the key and the URLs
    that were fetched."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    fetched: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        fetched.append(str(request.url))
        return httpx.Response(
            200, json={"keys": [{**jwk, "kid": "fb-kid", "alg": "RS256"}]}, headers={"cache-control": "max-age=600"}
        )

    keys = JwksCache(LIMITED_LOGIN_JWKS_URL, transport=httpx.MockTransport(handler))
    set_limited_login_verifier(FacebookLimitedLoginVerifier(keys=keys))
    yield key, fetched
    set_limited_login_verifier(None)


async def test_limited_login_verifier_checks_signature_audience_issuer_and_expiry(
    limited_login: tuple[Any, list[str]],
):
    key, fetched = limited_login
    verifier = get_limited_login_verifier()
    profile = await verifier.verify(_limited_login_token(key))
    assert profile.provider == AuthProvider.FACEBOOK
    assert profile.subject == "42" and profile.email == "fb@example.com" and profile.email_verified
    assert fetched == [LIMITED_LOGIN_JWKS_URL]

    no_email = await verifier.verify(_limited_login_token(key, email=None))
    assert no_email.email is None and not no_email.email_verified

    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    bad_tokens = [
        _limited_login_token(other_key),  # not signed by Facebook
        _limited_login_token(key, aud="999999"),  # issued to another app
        _limited_login_token(key, iss="https://evil.example.com"),
        _limited_login_token(key, exp=int(time.time()) - 3600),
        _limited_login_token(key, kid="unknown-kid"),
        jwt.encode({"sub": "1"}, "s" * 32, algorithm="HS256", headers={"kid": "fb-kid"}),  # alg confusion
        "not-a-jwt",
    ]
    for token in bad_tokens:
        with pytest.raises(InvalidProviderToken):
            await verifier.verify(token)
    assert len(fetched) == 2  # the cached keys served every check; one refresh for the unknown kid


async def test_facebook_sign_in_and_link_with_a_limited_login_id_token(
    client: AsyncClient, limited_login: tuple[Any, list[str]], facebook: FakeVerifier
):
    key, _ = limited_login
    id_token = _limited_login_token(key, sub="fb-ios-1", email="ios@example.com")
    resp = await client.post(f"{API}/auth/facebook", json={"id_token": id_token, "accept_terms": True})
    assert resp.status_code == 200, resp.text
    assert resp.json()["user"]["email"] == "ios@example.com"
    user_id = resp.json()["user"]["id"]

    # The same Facebook account through classic login (Android) reaches the same SportSpot account.
    facebook.add(FACEBOOK_TOKEN, "fb-ios-1", "ios@example.com")
    resp = await client.post(f"{API}/auth/facebook", json={"access_token": FACEBOOK_TOKEN})
    assert resp.status_code == 200 and resp.json()["user"]["id"] == user_id

    # Exactly one credential.
    for body in ({}, {"access_token": FACEBOOK_TOKEN, "id_token": id_token}):
        assert (await client.post(f"{API}/auth/facebook", json=body)).status_code == 422
    forged = _limited_login_token(rsa.generate_private_key(public_exponent=65537, key_size=2048))
    assert (await client.post(f"{API}/auth/facebook", json={"id_token": forged})).status_code == 401

    # Linking from an existing account works with an ID token too.
    player = await register(client)
    resp = await client.post(
        f"{API}/me/identities/facebook",
        headers=player["headers"],
        json={"id_token": _limited_login_token(key, sub="fb-ios-2", email=None)},
    )
    assert resp.status_code == 200, resp.text


async def test_mailbox_is_clean_between_tests():
    assert mailbox().outbox == []


async def test_purge_keeps_live_sessions(client: AsyncClient):
    from app.modules.auth.jobs import purge_expired_credentials

    user = await register(client)
    await purge_expired_credentials()
    assert (await client.get(f"{API}/me", headers=user["headers"])).status_code == 200


# --- Terms of Service ---------------------------------------------------------------------------


async def test_creating_an_account_requires_accepting_the_terms(client: AsyncClient, google: FakeVerifier):
    base = {"email": "terms@example.com", "password": "Secret123", "full_name": "T"}
    resp = await client.post(f"{API}/auth/register", json=base)
    assert resp.status_code == 422
    resp = await client.post(f"{API}/auth/register", json={**base, "accept_terms": False})
    assert resp.status_code == 422

    google.add(GOOGLE_TOKEN, "g-terms", "terms-g@gmail.com")
    resp = await client.post(f"{API}/auth/google", json={"id_token": GOOGLE_TOKEN})
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "terms_not_accepted"
    resp = await client.post(f"{API}/auth/google", json={"id_token": GOOGLE_TOKEN, "accept_terms": True})
    assert resp.status_code == 200 and resp.json()["is_new_user"] is True
    # Signing in to an existing account doesn't ask again.
    resp = await client.post(f"{API}/auth/google", json={"id_token": GOOGLE_TOKEN})
    assert resp.status_code == 200 and resp.json()["is_new_user"] is False


async def test_acceptance_is_recorded_with_the_version(client: AsyncClient):
    from sqlalchemy import select

    from app.core.config import get_settings
    from app.core.database import SessionFactory
    from app.modules.users.models import User

    await register(client, email="recorded@example.com")
    async with SessionFactory() as session:
        user = await session.scalar(select(User).where(User.email == "recorded@example.com"))
    assert user is not None
    assert user.terms_accepted_at is not None
    assert user.terms_version == get_settings().legal_version


async def test_legal_pages_are_public_html_in_both_languages(client: AsyncClient):
    resp = await client.get(f"{API}/legal/terms")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "Terms of Service" in resp.text and "<script" not in resp.text
    assert "script-src" not in resp.headers["content-security-policy"]
    assert "style-src 'unsafe-inline'" in resp.headers["content-security-policy"]
    greek = await client.get(f"{API}/legal/privacy", headers={"Accept-Language": "el-GR"})
    assert "Πολιτική Απορρήτου" in greek.text
    assert (await client.get(f"{API}/legal/terms?lang=el")).text.count("Όροι Χρήσης") >= 1
    assert (await client.get(f"{API}/legal/cookies")).status_code == 422
    assert (await client.get(f"{API}/legal/terms?lang=de")).status_code == 422
