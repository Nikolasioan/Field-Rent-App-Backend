"""Apple App Attest: verifying key attestations and request assertions.

Follows Apple's "Validating apps that connect to your server". Pure functions (no database, no
network), so every rule can be tested with locally made certificates and keys.

Attestation (once per install): the app makes a key pair in the Secure Enclave and asks Apple to
attest it, binding a one-time challenge from us. We check that Apple's certificate chain vouches for
the key, that the attestation is for our App ID and this challenge, and keep the public key.

Assertion (each protected request): the app signs a hash of the request with that key. We check the
signature, the App ID and that the signature counter went up, so an assertion can't be replayed.
"""

import base64
import binascii
import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import cbor2
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

# Apple App Attestation Root CA (https://www.apple.com/certificateauthority/Apple_App_Attestation_Root_CA.pem).
# SHA-256 fingerprint 1C:B9:82:3B:A2:8B:A6:AD:2D:33:A0:06:94:1D:E2:AE:4F:51:3E:F1:D4:E8:31:B9:F7:E0:FA:7B:62:42:C9:32
APPLE_APP_ATTEST_ROOT_CA_PEM = b"""-----BEGIN CERTIFICATE-----
MIICITCCAaegAwIBAgIQC/O+DvHN0uD7jG5yH2IXmDAKBggqhkjOPQQDAzBSMSYw
JAYDVQQDDB1BcHBsZSBBcHAgQXR0ZXN0YXRpb24gUm9vdCBDQTETMBEGA1UECgwK
QXBwbGUgSW5jLjETMBEGA1UECAwKQ2FsaWZvcm5pYTAeFw0yMDAzMTgxODMyNTNa
Fw00NTAzMTUwMDAwMDBaMFIxJjAkBgNVBAMMHUFwcGxlIEFwcCBBdHRlc3RhdGlv
biBSb290IENBMRMwEQYDVQQKDApBcHBsZSBJbmMuMRMwEQYDVQQIDApDYWxpZm9y
bmlhMHYwEAYHKoZIzj0CAQYFK4EEACIDYgAERTHhmLW07ATaFQIEVwTtT4dyctdh
NbJhFs/Ii2FdCgAHGbpphY3+d8qjuDngIN3WVhQUBHAoMeQ/cLiP1sOUtgjqK9au
Yen1mMEvRq9Sk3Jm5X8U62H+xTD3FE9TgS41o0IwQDAPBgNVHRMBAf8EBTADAQH/
MB0GA1UdDgQWBBSskRBTM72+aEH/pwyp5frq5eWKoTAOBgNVHQ8BAf8EBAMCAQYw
CgYIKoZIzj0EAwMDaAAwZQIwQgFGnByvsiVbpTKwSga0kP0e8EeDS4+sQmTvb7vn
53O5+FRXgeLhpJ06ysC5PrOyAjEAp5U4xDgEgllF7En3VcE3iexZZtKeYnpqtijV
oyFraWVIyd/dganmrduC1bmTBGwD
-----END CERTIFICATE-----
"""

NONCE_EXTENSION_OID = x509.ObjectIdentifier("1.2.840.113635.100.8.2")
AAGUID_PRODUCTION = b"appattest" + b"\x00" * 7
AAGUID_DEVELOPMENT = b"appattestdevelop"
_ATTESTED_CREDENTIAL_DATA = 0x40  # authenticator data flag: aaguid and credential id follow

_root: x509.Certificate | None = None


def apple_root() -> x509.Certificate:
    global _root
    if _root is None:
        _root = x509.load_pem_x509_certificate(APPLE_APP_ATTEST_ROOT_CA_PEM)
    return _root


def set_apple_root(certificate: x509.Certificate | None) -> None:
    """Tests attest keys with their own CA; nothing else should call this."""
    global _root
    _root = certificate


class AppAttestError(Exception):
    """The attestation or assertion is not genuine. `reason` is short and safe to log."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class AuthenticatorData:
    rp_id_hash: bytes
    flags: int
    counter: int
    aaguid: bytes | None = None
    credential_id: bytes | None = None


@dataclass(frozen=True)
class AttestedKey:
    key_id: str
    public_key: bytes  # DER SubjectPublicKeyInfo
    development: bool


def decode_key_id(key_id: str) -> bytes:
    """The app's key identifier: base64 of SHA-256 of the public key (32 bytes)."""
    try:
        raw = base64.b64decode(key_id, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AppAttestError("invalid_key_id") from exc
    if len(raw) != 32:
        raise AppAttestError("invalid_key_id")
    return raw


def parse_authenticator_data(data: bytes) -> AuthenticatorData:
    """rpIdHash (32) | flags (1) | counter (4, big endian) | [aaguid (16) | idLength (2) | credentialId | ...]"""
    if len(data) < 37:
        raise AppAttestError("malformed_authenticator_data")
    flags = data[32]
    counter = int.from_bytes(data[33:37], "big")
    if not flags & _ATTESTED_CREDENTIAL_DATA:
        return AuthenticatorData(data[:32], flags, counter)
    if len(data) < 55:
        raise AppAttestError("malformed_authenticator_data")
    length = int.from_bytes(data[53:55], "big")
    credential_id = data[55 : 55 + length]
    if len(credential_id) != length:
        raise AppAttestError("malformed_authenticator_data")
    return AuthenticatorData(data[:32], flags, counter, data[37:53], credential_id)


def _cbor_map(data: bytes) -> dict[str, Any]:
    try:
        value = cbor2.loads(data)
    except Exception as exc:  # cbor2 raises several types for hostile input
        raise AppAttestError("malformed_cbor") from exc
    if not isinstance(value, dict):
        raise AppAttestError("malformed_cbor")
    return value


def _der_element(data: bytes, expected_tag: int) -> bytes:
    """The content of the single DER element `data` must start with (short or long length form)."""
    if len(data) < 2 or data[0] != expected_tag:
        raise AppAttestError("malformed_nonce")
    length, offset = data[1], 2
    if length & 0x80:
        size = length & 0x7F
        if size == 0 or size > 2 or len(data) < 2 + size:
            raise AppAttestError("malformed_nonce")
        length, offset = int.from_bytes(data[2 : 2 + size], "big"), 2 + size
    content = data[offset : offset + length]
    if len(content) != length:
        raise AppAttestError("malformed_nonce")
    return content


def _certificate_nonce(certificate: x509.Certificate) -> bytes:
    """Apple's extension: SEQUENCE { [1] EXPLICIT OCTET STRING nonce }."""
    try:
        extension = certificate.extensions.get_extension_for_oid(NONCE_EXTENSION_OID).value
    except x509.ExtensionNotFound as exc:
        raise AppAttestError("missing_nonce") from exc
    if not isinstance(extension, x509.UnrecognizedExtension):
        raise AppAttestError("malformed_nonce")
    return _der_element(_der_element(_der_element(extension.value, 0x30), 0xA1), 0x04)


def _verify_chain(chain: list[x509.Certificate], root: x509.Certificate, now: datetime) -> None:
    """Each certificate is signed by the next, the last by Apple's root, all valid now."""
    issuers = [*chain[1:], root]
    for certificate, issuer in zip(chain, issuers, strict=True):
        try:
            certificate.verify_directly_issued_by(issuer)
        except (ValueError, TypeError, InvalidSignature) as exc:
            raise AppAttestError("untrusted_certificate") from exc
        if not certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc:
            raise AppAttestError("expired_certificate")
    for intermediate in chain[1:]:
        try:
            constraints = intermediate.extensions.get_extension_for_class(x509.BasicConstraints).value
        except x509.ExtensionNotFound as exc:
            raise AppAttestError("untrusted_certificate") from exc
        if not constraints.ca:
            raise AppAttestError("untrusted_certificate")


def _ec_public_key(der: bytes) -> ec.EllipticCurvePublicKey:
    key = serialization.load_der_public_key(der)
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise AppAttestError("wrong_key_type")
    return key


def verify_attestation(
    *,
    key_id: str,
    attestation: bytes,
    challenge: str,
    app_id: str,
    allow_development: bool,
    root: x509.Certificate | None = None,
    now: datetime | None = None,
) -> AttestedKey:
    """Apple's nine attestation checks. Raises AppAttestError with the first one that fails."""
    key_hash = decode_key_id(key_id)
    statement = _cbor_map(attestation)
    if statement.get("fmt") != "apple-appattest":
        raise AppAttestError("wrong_format")
    auth_data = statement.get("authData")
    att_stmt = statement.get("attStmt")
    if not isinstance(auth_data, bytes) or not isinstance(att_stmt, dict):
        raise AppAttestError("malformed_attestation")
    x5c = att_stmt.get("x5c")
    if not isinstance(x5c, list) or not 2 <= len(x5c) <= 4 or not all(isinstance(c, bytes) for c in x5c):
        raise AppAttestError("malformed_attestation")
    try:
        chain = [x509.load_der_x509_certificate(c) for c in x5c]
    except ValueError as exc:
        raise AppAttestError("malformed_certificate") from exc

    # 1. The credential certificate chains up to Apple's App Attestation root.
    _verify_chain(chain, root or apple_root(), now or datetime.now(UTC))
    credential = chain[0]

    # 2-4. The certificate's nonce is SHA-256(authData || SHA-256(challenge)): this attestation was
    # made for the challenge we issued.
    client_data_hash = hashlib.sha256(challenge.encode()).digest()
    nonce = hashlib.sha256(auth_data + client_data_hash).digest()
    if not hmac.compare_digest(_certificate_nonce(credential), nonce):
        raise AppAttestError("nonce_mismatch")

    # 5. The key id is the SHA-256 of the attested public key (uncompressed point).
    public_key = credential.public_key()
    if not isinstance(public_key, ec.EllipticCurvePublicKey) or not isinstance(public_key.curve, ec.SECP256R1):
        raise AppAttestError("wrong_key_type")
    point = public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    if not hmac.compare_digest(hashlib.sha256(point).digest(), key_hash):
        raise AppAttestError("key_id_mismatch")

    parsed = parse_authenticator_data(auth_data)
    # 6. Made by our app (Team ID + bundle id).
    if not hmac.compare_digest(parsed.rp_id_hash, hashlib.sha256(app_id.encode()).digest()):
        raise AppAttestError("wrong_app")
    # 7. A brand-new key.
    if parsed.counter != 0:
        raise AppAttestError("counter_not_zero")
    # 8. Production (App Store, TestFlight) or, when allowed, development environment.
    if parsed.aaguid == AAGUID_PRODUCTION:
        development = False
    elif parsed.aaguid == AAGUID_DEVELOPMENT and allow_development:
        development = True
    else:
        raise AppAttestError("wrong_environment")
    # 9. The credential is this key.
    if parsed.credential_id is None or not hmac.compare_digest(parsed.credential_id, key_hash):
        raise AppAttestError("credential_mismatch")

    der = public_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return AttestedKey(key_id=key_id, public_key=der, development=development)


def verify_assertion(*, assertion: bytes, client_data: bytes, public_key: bytes, app_id: str, counter: int) -> int:
    """Check one assertion over `client_data` with an attested key whose last counter is `counter`.
    Returns the new counter, which the caller must store (and only accept if still higher)."""
    statement = _cbor_map(assertion)
    signature = statement.get("signature")
    auth_data = statement.get("authenticatorData")
    if not isinstance(signature, bytes) or not isinstance(auth_data, bytes):
        raise AppAttestError("malformed_assertion")

    # The key signed nonce = SHA-256(authenticatorData || SHA-256(clientData)) (ECDSA P-256, SHA-256).
    nonce = hashlib.sha256(auth_data + hashlib.sha256(client_data).digest()).digest()
    try:
        _ec_public_key(public_key).verify(signature, nonce, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError) as exc:
        raise AppAttestError("bad_signature") from exc

    parsed = parse_authenticator_data(auth_data)
    if not hmac.compare_digest(parsed.rp_id_hash, hashlib.sha256(app_id.encode()).digest()):
        raise AppAttestError("wrong_app")
    if parsed.counter <= counter:
        raise AppAttestError("replayed")
    return parsed.counter
