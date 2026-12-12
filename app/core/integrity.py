"""Play Integrity API: is this request coming from our genuine app on a genuine Android device?

The app asks Google Play for a *standard* integrity token bound to the request it is about to send
(``requestHash``, see :func:`request_hash`) and sends it in the ``X-Integrity-Token`` header. Here
we have Google decode the token and check that:

- it was issued for this exact request (same method, path and body) and is fresh,
- the app is our package, recognized by Google Play and signed with our certificate,
- the device passes the configured integrity label.

Protected endpoints (sign-up, sign-in, password reset, bookings, reviews, new venues) declare
``Depends(RequireIntegrity("action"))``. The mode setting decides what happens with a failure:

- ``off`` (default, development and debug builds): tokens are ignored.
- ``monitor``: verdicts are checked and failures logged, nothing is blocked. Use it first in
  production to see how many real users would be affected.
- ``enforce``: failures get ``403 integrity_failed``.

If Google itself can't be reached the request is let through (and logged): an outage at Google
should not lock everyone out. A token Google says is invalid, a replayed token (Google clears the
verdicts of a token decoded twice) or a token for a different request is always a failure.

The iOS app sends an Apple App Attest assertion instead, under the same header and mode:
``ios.<keyId>.<base64 assertion>``. The key was attested once (app/modules/integrity) and now signs
the same request hash; its signature counter must go up with every request, so an assertion can't
be replayed. Until ``APPLE_TEAM_ID`` is set, iOS proofs count as unavailable (let through, logged).
"""

import base64
import binascii
import hashlib
import logging
import re
import time
from typing import Any, Protocol

import httpx
from fastapi import Request

from app.core.config import Settings, get_settings
from app.core.errors import Forbidden
from app.core.google import GoogleAuthError, get_service_account
from app.core.rate_limit import client_ip

logger = logging.getLogger(__name__)

INTEGRITY_HEADER = "X-Integrity-Token"
_SCOPE = "https://www.googleapis.com/auth/playintegrity"
_MAX_TOKEN_LENGTH = 16_384  # real tokens are a few KB; don't forward junk to Google
IOS_TOKEN_PREFIX = "ios."  # noqa: S105 — a format marker, not a secret
_IOS_TOKEN = re.compile(r"^ios\.([A-Za-z0-9+/]{43}=)\.([A-Za-z0-9+/]+={0,2})$")


class IntegrityUnavailable(Exception):
    """Google could not be asked (network, quota, configuration). The request is let through."""


class InvalidIntegrityToken(Exception):
    """Google rejected the token as malformed or not issued for this app."""


class IntegrityDecoder(Protocol):
    async def decode(self, token: str) -> dict[str, Any]: ...


class GooglePlayIntegrityDecoder:
    """Server-side decryption and verification through ``decodeIntegrityToken``."""

    async def decode(self, token: str) -> dict[str, Any]:
        account = get_service_account()
        if account is None:
            raise IntegrityUnavailable("No Google service account configured")
        package = get_settings().android_package_name
        try:
            access = await account.access_token(_SCOPE)
            async with httpx.AsyncClient(timeout=8) as client:
                response = await client.post(
                    f"https://playintegrity.googleapis.com/v1/{package}:decodeIntegrityToken",
                    json={"integrity_token": token},
                    headers={"Authorization": f"Bearer {access}"},
                )
        except (httpx.HTTPError, GoogleAuthError) as exc:
            raise IntegrityUnavailable(str(exc)) from exc
        if response.status_code == 400:
            raise InvalidIntegrityToken()
        if response.status_code != 200:
            raise IntegrityUnavailable(f"decodeIntegrityToken answered {response.status_code}")
        payload = response.json().get("tokenPayloadExternal")
        if not isinstance(payload, dict):
            raise InvalidIntegrityToken()
        return payload


class AppAttestVerifier(Protocol):
    async def verify(self, key_id: str, assertion: bytes, client_data: bytes) -> str | None:
        """The reason the assertion fails, or None when it passes. Raises IntegrityUnavailable when
        it can't be checked at all."""
        ...


_decoder: IntegrityDecoder = GooglePlayIntegrityDecoder()
_app_attest: AppAttestVerifier | None = None


def set_app_attest_verifier(verifier: AppAttestVerifier | None) -> None:
    """Registered by the application at start-up (the keys live in app/modules/integrity)."""
    global _app_attest
    _app_attest = verifier


def set_decoder(decoder: IntegrityDecoder) -> None:
    global _decoder
    _decoder = decoder


def get_decoder() -> IntegrityDecoder:
    return _decoder


def request_hash(method: str, path: str, body: bytes) -> str:
    """What the app puts in ``requestHash``: SHA-256 (hex) of ``METHOD\\nPATH\\nSHA256(body)``.

    Binding the token to the method, path and exact body means a token captured from one request
    can't be reused for another (a different booking, another email address...)."""
    canonical = f"{method.upper()}\n{path}\n{hashlib.sha256(body).hexdigest()}"
    return hashlib.sha256(canonical.encode()).hexdigest()


def _normalize_digest(value: str) -> str:
    """Certificate digests appear as base64url (in tokens) or hex with colons (Play Console)."""
    cleaned = value.strip().replace(":", "")
    try:
        if len(cleaned) == 64:
            return bytes.fromhex(cleaned).hex()
    except ValueError:
        pass
    try:
        padded = cleaned + "=" * (-len(cleaned) % 4)
        return base64.urlsafe_b64decode(padded.replace("+", "-").replace("/", "_")).hex()
    except (ValueError, binascii.Error):
        return cleaned.lower()


def evaluate(payload: dict[str, Any], expected_hash: str, settings: Settings, now_ms: int | None = None) -> str | None:
    """The reason the verdict fails, or None when it passes. Request details are checked first,
    as Google recommends, before trusting any verdict."""
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    details = payload.get("requestDetails") or {}
    if details.get("requestPackageName") != settings.android_package_name:
        return "wrong_package"
    if details.get("requestHash") != expected_hash:
        return "request_mismatch"
    try:
        issued = int(details.get("timestampMillis", 0))
    except (TypeError, ValueError):
        return "stale_token"
    if abs(now_ms - issued) > settings.play_integrity_max_age_seconds * 1000:
        return "stale_token"

    app = payload.get("appIntegrity") or {}
    if app.get("appRecognitionVerdict") != "PLAY_RECOGNIZED":
        return "app_not_recognized"
    if app.get("packageName") != settings.android_package_name:
        return "wrong_package"
    if settings.play_integrity_cert_digests:
        allowed = {_normalize_digest(d) for d in settings.play_integrity_cert_digests}
        presented = {_normalize_digest(d) for d in app.get("certificateSha256Digest") or []}
        if not presented & allowed:
            return "wrong_certificate"

    labels = (payload.get("deviceIntegrity") or {}).get("deviceRecognitionVerdict") or []
    required = settings.play_integrity_device_label
    # A device meeting the stronger labels also meets the weaker ones.
    accepted = {
        "MEETS_BASIC_INTEGRITY": {"MEETS_BASIC_INTEGRITY", "MEETS_DEVICE_INTEGRITY", "MEETS_STRONG_INTEGRITY"},
        "MEETS_DEVICE_INTEGRITY": {"MEETS_DEVICE_INTEGRITY", "MEETS_STRONG_INTEGRITY"},
        "MEETS_STRONG_INTEGRITY": {"MEETS_STRONG_INTEGRITY"},
    }.get(required, {required})
    if not accepted & set(labels):
        return "device_integrity"
    return None


class RequireIntegrity:
    """Route dependency for endpoints that only the genuine app should be able to call. List it
    after the endpoint's rate limits, so floods are stopped before anything is sent to Google."""

    def __init__(self, action: str) -> None:
        self.action = action

    async def __call__(self, request: Request) -> None:
        settings = get_settings()
        if settings.play_integrity_mode == "off":
            return
        reason = await self._check(request, settings)
        if reason is None:
            return
        ios = request.headers.get(INTEGRITY_HEADER, "").strip().startswith(IOS_TOKEN_PREFIX)
        logger.warning(
            "Integrity check failed: action=%s platform=%s reason=%s ip=%s mode=%s",
            self.action,
            "ios" if ios else "android",
            reason,
            client_ip(request),
            settings.play_integrity_mode,
        )
        if settings.play_integrity_mode == "enforce":
            store = "the App Store" if ios else "Google Play"
            raise Forbidden(
                f"We couldn't verify this request. Please use the latest SportSpot app from {store}.",
                code="integrity_failed",
            )

    async def _check(self, request: Request, settings: Settings) -> str | None:
        token = request.headers.get(INTEGRITY_HEADER, "").strip()
        if not token:
            return "missing_token"
        if len(token) > _MAX_TOKEN_LENGTH:
            return "invalid_token"
        if token.startswith(IOS_TOKEN_PREFIX):
            return await self._check_ios(token, request)
        try:
            payload = await get_decoder().decode(token)
        except InvalidIntegrityToken:
            return "invalid_token"
        except IntegrityUnavailable:
            logger.warning("Play Integrity unavailable, request allowed: action=%s", self.action, exc_info=True)
            return None
        expected = request_hash(request.method, request.url.path, await request.body())
        return evaluate(payload, expected, settings)

    async def _check_ios(self, token: str, request: Request) -> str | None:
        match = _IOS_TOKEN.match(token)
        if match is None:
            return "invalid_token"
        key_id, encoded = match.groups()
        try:
            assertion = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            return "invalid_token"
        if _app_attest is None:
            logger.warning("App Attest verifier not registered, request allowed: action=%s", self.action)
            return None
        # The app signed SHA-256 of the request hash (hex, as text): the same binding as on Android.
        expected = request_hash(request.method, request.url.path, await request.body())
        try:
            return await _app_attest.verify(key_id, assertion, expected.encode())
        except IntegrityUnavailable:
            logger.warning("App Attest unavailable, request allowed: action=%s", self.action, exc_info=True)
            return None
