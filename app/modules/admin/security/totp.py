"""Time-based one-time passwords (RFC 6238, as used by Google Authenticator, 1Password, Authy...).

Six digits, 30-second steps, HMAC-SHA1: the defaults every authenticator app supports.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

DIGITS = 6
PERIOD = 30
# Accept the previous and next step as well, for clocks that are a little off.
DRIFT_STEPS = 1


def generate_secret() -> str:
    """160 random bits, base32 without padding (what authenticator apps expect)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _code_at(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**DIGITS).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // PERIOD)


def code_at(secret: str, step: int) -> str:
    return _code_at(secret, step)


def verify(secret: str, code: str, *, last_used_step: int | None, now: float | None = None) -> int | None:
    """The time step the code belongs to, or None. A step at or before last_used_step is refused, so
    a code seen over someone's shoulder (or replayed) can't be used again."""
    if len(code) != DIGITS or not code.isdigit():
        return None
    step = current_step(now)
    matched: int | None = None
    for candidate in range(step - DRIFT_STEPS, step + DRIFT_STEPS + 1):
        # Check every candidate (no early exit), so timing doesn't reveal which one matched.
        if hmac.compare_digest(_code_at(secret, candidate), code) and matched is None:
            matched = candidate
    if matched is None or (last_used_step is not None and matched <= last_used_step):
        return None
    return matched


def provisioning_uri(secret: str, account: str, issuer: str) -> str:
    """otpauth:// link shown as a QR code to add the account to an authenticator app."""
    label = quote(f"{issuer}:{account}")
    query = urlencode({"secret": secret, "issuer": issuer, "algorithm": "SHA1", "digits": DIGITS, "period": PERIOD})
    return f"otpauth://totp/{label}?{query}"
