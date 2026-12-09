"""Play Integrity: request binding, verdict checks and the off / monitor / enforce modes."""

import time
from typing import Any

import pytest
from httpx import AsyncClient

from app.core import integrity
from app.core.config import get_settings
from app.core.integrity import IntegrityUnavailable, InvalidIntegrityToken, evaluate, request_hash
from tests.conftest import API, register

PACKAGE = "com.sportspot.app"


def payload(req_hash: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "requestDetails": {
            "requestPackageName": PACKAGE,
            "requestHash": req_hash,
            "timestampMillis": str(int(time.time() * 1000)),
        },
        "appIntegrity": {
            "appRecognitionVerdict": "PLAY_RECOGNIZED",
            "packageName": PACKAGE,
            "certificateSha256Digest": ["6a6a1474b5cbbb2b1aa57e0bc3"],
            "versionCode": "1",
        },
        "deviceIntegrity": {"deviceRecognitionVerdict": ["MEETS_DEVICE_INTEGRITY"]},
        "accountDetails": {"appLicensingVerdict": "LICENSED"},
    }
    for path, value in overrides.items():
        section, key = path.split(".")
        body[section][key] = value
    return body


class FakeDecoder:
    """Stands in for Google: the token *is* the key of a prepared payload."""

    def __init__(self) -> None:
        self.payloads: dict[str, dict[str, Any]] = {}
        self.unavailable = False

    async def decode(self, token: str) -> dict[str, Any]:
        if self.unavailable:
            raise IntegrityUnavailable()
        if token not in self.payloads:
            raise InvalidIntegrityToken()
        return self.payloads.pop(token)  # Google clears verdicts of a token decoded twice


@pytest.fixture
def decoder(monkeypatch: pytest.MonkeyPatch) -> FakeDecoder:
    fake = FakeDecoder()
    monkeypatch.setattr(integrity, "_decoder", fake)
    return fake


@pytest.fixture
def enforce(monkeypatch: pytest.MonkeyPatch) -> Any:
    return lambda mode="enforce": monkeypatch.setattr(get_settings(), "play_integrity_mode", mode)


def test_verdict_checks() -> None:
    settings = get_settings()
    h = request_hash("POST", "/api/v1/auth/login", b'{"a":1}')
    assert evaluate(payload(h), h, settings) is None
    assert evaluate(payload(h), request_hash("POST", "/api/v1/auth/login", b'{"a":2}'), settings) == "request_mismatch"
    assert evaluate(payload(h, **{"requestDetails.requestPackageName": "evil.app"}), h, settings) == "wrong_package"
    assert evaluate(payload(h, **{"requestDetails.timestampMillis": "1000"}), h, settings) == "stale_token"
    assert (
        evaluate(payload(h, **{"appIntegrity.appRecognitionVerdict": "UNRECOGNIZED_VERSION"}), h, settings)
        == "app_not_recognized"
    )
    assert evaluate(payload(h, **{"deviceIntegrity.deviceRecognitionVerdict": []}), h, settings) == "device_integrity"
    strong = payload(h, **{"deviceIntegrity.deviceRecognitionVerdict": ["MEETS_STRONG_INTEGRITY"]})
    assert evaluate(strong, h, settings) is None


def test_certificate_pinning(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    h = request_hash("POST", "/x", b"")
    digest = "ab" * 32
    import base64

    as_b64 = base64.urlsafe_b64encode(bytes.fromhex(digest)).decode().rstrip("=")
    monkeypatch.setattr(settings, "play_integrity_cert_digests", [":".join(digest[i : i + 2] for i in range(0, 64, 2))])
    assert evaluate(payload(h, **{"appIntegrity.certificateSha256Digest": [as_b64]}), h, settings) is None
    assert evaluate(payload(h), h, settings) == "wrong_certificate"


async def _login(client: AsyncClient, email: str, token: str | None = None) -> Any:
    headers = {"Content-Type": "application/json"} | ({"X-Integrity-Token": token} if token else {})
    return await client.post(
        f"{API}/auth/login", headers=headers, content=f'{{"email":"{email}","password":"Secret123"}}'.encode()
    )


async def test_enforce_mode_blocks_requests_without_a_genuine_app(
    client: AsyncClient, decoder: FakeDecoder, enforce: Any
) -> None:
    player = await register(client)
    enforce()
    resp = await _login(client, player["email"])
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "integrity_failed"
    resp = await _login(client, player["email"], "garbage")
    assert resp.status_code == 403

    body = f'{{"email":"{player["email"]}","password":"Secret123"}}'.encode()
    decoder.payloads["good"] = payload(request_hash("POST", f"{API}/auth/login", body))
    resp = await _login(client, player["email"], "good")
    assert resp.status_code == 200, resp.text
    resp = await _login(client, player["email"], "good")  # replayed token
    assert resp.status_code == 403

    # A token minted for someone else's login can't be reused for this one.
    decoder.payloads["other"] = payload(request_hash("POST", f"{API}/auth/login", b'{"email":"x@y.z"}'))
    resp = await _login(client, player["email"], "other")
    assert resp.status_code == 403

    # Endpoints that aren't protected are unaffected.
    resp = await client.get(f"{API}/me", headers=player["headers"])
    assert resp.status_code == 200


async def test_google_outage_and_monitor_mode_let_requests_through(
    client: AsyncClient, decoder: FakeDecoder, enforce: Any
) -> None:
    player = await register(client)
    enforce()
    decoder.unavailable = True
    assert (await _login(client, player["email"], "anything")).status_code == 200
    decoder.unavailable = False
    enforce("monitor")
    assert (await _login(client, player["email"])).status_code == 200
    enforce("off")
    assert (await _login(client, player["email"], "garbage")).status_code == 200


def test_request_hash_matches_the_android_client() -> None:
    # Same vector as IntegrityInterceptorTest on Android: both sides must hash a request identically.
    body = b'{"email":"a@b.co"}'
    expected = "f875e1d435ade8b44c572af44bd56ecfeeaa334fac540aa3dab0d53bdeac20c6"
    assert request_hash("POST", "/api/v1/auth/login", body) == expected
