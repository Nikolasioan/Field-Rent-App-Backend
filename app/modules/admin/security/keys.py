"""Keys and tokens for admin accounts.

- Authenticator secrets are encrypted at rest with AES-256-GCM under a key derived from
  ADMIN_SECRET_KEY, so a database dump alone can't produce valid codes.
- Session, challenge and setup tokens are 256-bit random values; only their SHA-256 is stored.
- The CSRF token is an HMAC of the session token: nothing to store, and it can't be derived without
  both the cookie and the server key.
- Recovery codes are stored as keyed hashes.
"""

import base64
import hashlib
import hmac
import secrets
from functools import lru_cache

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings

_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i look-alikes
RECOVERY_CODE_COUNT = 10


@lru_cache
def _master_key() -> bytes:
    settings = get_settings()
    # Development and tests fall back to a key derived from JWT_SECRET; production refuses to start
    # without a separate ADMIN_SECRET_KEY (see Settings).
    source = settings.admin_secret_key or settings.jwt_secret
    return source.get_secret_value().encode()


def _derive(purpose: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"sportspot-admin", info=purpose).derive(_master_key())


@lru_cache
def _encryption_key() -> bytes:
    return _derive(b"totp-secret-encryption")


@lru_cache
def _mac_key() -> bytes:
    return _derive(b"admin-token-mac")


def encrypt_secret(plaintext: str, *, account_id: str) -> str:
    """AES-GCM with a random nonce; the account id is bound as associated data, so a secret copied
    to another account's row doesn't decrypt."""
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(_encryption_key()).encrypt(nonce, plaintext.encode(), account_id.encode())
    return "v1." + base64.urlsafe_b64encode(nonce + sealed).decode()


def decrypt_secret(token: str, *, account_id: str) -> str:
    if not token.startswith("v1."):
        raise ValueError("Unknown secret format")
    raw = base64.urlsafe_b64decode(token[3:])
    return AESGCM(_encryption_key()).decrypt(raw[:12], raw[12:], account_id.encode()).decode()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_token_for(session_token: str) -> str:
    return hmac.new(_mac_key(), b"csrf:" + session_token.encode(), hashlib.sha256).hexdigest()


def generate_recovery_codes() -> list[str]:
    """Ten codes like "k7m2-x9qp-4h": 50 bits each, easy to type."""

    def one() -> str:
        chars = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))
        return f"{chars[:4]}-{chars[4:8]}-{chars[8:]}"

    return [one() for _ in range(RECOVERY_CODE_COUNT)]


def normalize_recovery_code(code: str) -> str:
    return "".join(ch for ch in code.lower() if ch.isalnum())


def hash_recovery_code(code: str) -> str:
    return hmac.new(_mac_key(), b"recovery:" + normalize_recovery_code(code).encode(), hashlib.sha256).hexdigest()


def looks_like_recovery_code(code: str) -> bool:
    normalized = normalize_recovery_code(code)
    return len(normalized) == 10 and all(ch in _RECOVERY_ALPHABET for ch in normalized)
