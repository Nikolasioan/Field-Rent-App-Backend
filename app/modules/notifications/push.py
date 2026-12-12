"""Push delivery providers: Firebase Cloud Messaging (HTTP v1), console (development) and memory
(tests).

On Android, messages are *data* messages: the app builds the notification itself, so it can use the
right channel, replace an earlier notification about the same booking, group a venue's bookings and
open the exact screen on tap, whether the app is open, in the background or closed.

iOS does not wake a closed app for a data message, so iOS devices get an APNs *alert* as well: the
system shows the title and body, groups by `thread-id`, replaces by `apns-collapse-id`, and the app's
notification service extension (`mutable-content`) can still adjust it. The same data keys travel
along, so tapping opens the same screen as on Android.
"""

import hashlib
import logging
import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

import httpx

from app.core.config import get_settings
from app.core.google import GoogleAuthError, get_service_account

logger = logging.getLogger(__name__)

_FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"


class SendResult(StrEnum):
    OK = "ok"
    INVALID_TOKEN = "invalid_token"  # noqa: S105 — app uninstalled or token rotated: forget this device
    RETRY = "retry"  # temporary (quota, Google unavailable): try again later
    FAILED = "failed"  # permanent problem with this message


@dataclass(frozen=True)
class PushMessage:
    token: str
    data: dict[str, str]
    high_priority: bool
    ttl_seconds: int
    collapse_key: str | None = None
    platform: str = "android"  # "android" | "ios", as the device registered


# APNs refuses an apns-collapse-id over 64 bytes.
_APNS_COLLAPSE_ID_MAX = 64


def _apns_collapse_id(key: str) -> str:
    if len(key.encode()) <= _APNS_COLLAPSE_ID_MAX:
        return key
    return hashlib.sha256(key.encode()).hexdigest()  # 64 hex characters, still stable per key


def apns_config(message: PushMessage, now: float | None = None) -> dict[str, object]:
    """The `apns` block of an FCM v1 message for an iOS device."""
    ttl = max(0, message.ttl_seconds)
    headers = {
        "apns-push-type": "alert",
        "apns-priority": "10" if message.high_priority else "5",
        # 0 means "deliver now or never"; otherwise an absolute UNIX time.
        "apns-expiration": str(int((time.time() if now is None else now) + ttl) if ttl else 0),
    }
    if message.collapse_key:
        headers["apns-collapse-id"] = _apns_collapse_id(message.collapse_key)
    aps: dict[str, object] = {
        "alert": {"title": message.data.get("title", ""), "body": message.data.get("body", "")},
        "sound": "default",
        "mutable-content": 1,
    }
    thread = message.data.get("tag") or message.data.get("category")
    if thread:
        aps["thread-id"] = thread
    return {"headers": headers, "payload": {"aps": aps}}


def fcm_message(message: PushMessage) -> dict[str, object]:
    """The FCM v1 `message` object for one device."""
    body: dict[str, object] = {"token": message.token, "data": message.data}
    if message.platform == "ios":
        body["apns"] = apns_config(message)
    else:
        android: dict[str, object] = {
            "priority": "HIGH" if message.high_priority else "NORMAL",
            "ttl": f"{max(0, message.ttl_seconds)}s",
        }
        if message.collapse_key:
            android["collapse_key"] = message.collapse_key
        body["android"] = android
    return body


class PushProvider(Protocol):
    async def send(self, message: PushMessage) -> SendResult: ...


class FcmProvider:
    def __init__(self) -> None:
        self._client = httpx.AsyncClient(timeout=10)

    async def send(self, message: PushMessage) -> SendResult:
        account = get_service_account()
        if account is None:
            return SendResult.FAILED
        try:
            access = await account.access_token(_FCM_SCOPE)
            response = await self._client.post(
                f"https://fcm.googleapis.com/v1/projects/{account.project_id}/messages:send",
                json={"message": fcm_message(message)},
                headers={"Authorization": f"Bearer {access}"},
            )
        except (httpx.HTTPError, GoogleAuthError):
            logger.warning("FCM unreachable", exc_info=True)
            return SendResult.RETRY
        if response.status_code == 200:
            return SendResult.OK
        return _classify(response)


def _classify(response: httpx.Response) -> SendResult:
    """Map FCM v1 errors (https://firebase.google.com/docs/reference/fcm/rest/v1/ErrorCode)."""
    try:
        error = response.json().get("error", {})
    except ValueError:
        error = {}
    codes = {str(d.get("errorCode")) for d in error.get("details", []) if isinstance(d, dict)}
    status = str(error.get("status", ""))
    if codes & {"UNREGISTERED", "SENDER_ID_MISMATCH"} or response.status_code == 404:
        return SendResult.INVALID_TOKEN
    if response.status_code == 400 and status == "INVALID_ARGUMENT" and not codes - {"INVALID_ARGUMENT"}:
        # FCM answers INVALID_ARGUMENT for a malformed registration token too.
        return SendResult.INVALID_TOKEN
    if response.status_code in (429, 500, 502, 503, 504) or codes & {"QUOTA_EXCEEDED", "UNAVAILABLE", "INTERNAL"}:
        return SendResult.RETRY
    logger.error("FCM rejected a message: %s %s", response.status_code, response.text[:300])
    return SendResult.FAILED


class ConsoleProvider:
    """Development: print what would be pushed."""

    async def send(self, message: PushMessage) -> SendResult:
        logger.info("PUSH to …%s: %s — %s", message.token[-6:], message.data.get("title"), message.data.get("body"))
        return SendResult.OK


@dataclass
class MemoryProvider:
    """Tests: keep every message; tokens listed in `invalid` behave like uninstalled apps."""

    sent: list[PushMessage] = field(default_factory=list)
    invalid: set[str] = field(default_factory=set)

    async def send(self, message: PushMessage) -> SendResult:
        if message.token in self.invalid:
            return SendResult.INVALID_TOKEN
        self.sent.append(message)
        return SendResult.OK


_provider: PushProvider | None = None


def get_push_provider() -> PushProvider:
    global _provider
    if _provider is None:
        settings = get_settings()
        name = settings.push_provider or ("fcm" if settings.google_service_account_configured else "console")
        _provider = {"fcm": FcmProvider, "memory": MemoryProvider, "console": ConsoleProvider}.get(
            name, ConsoleProvider
        )()
        logger.info("Push provider: %s", name)
        if name == "console" and settings.is_production:
            logger.warning("Push notifications are not configured: set GOOGLE_SERVICE_ACCOUNT_FILE")
    return _provider


def set_push_provider(provider: PushProvider | None) -> None:
    global _provider
    _provider = provider
