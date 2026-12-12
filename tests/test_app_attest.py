"""Apple App Attest (iOS): key attestation, request assertions and the integrity header.

Apple's real chain can't be produced in tests, so a local CA stands in for Apple's App Attestation
root; every other rule is the production code path."""

import base64
import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import cbor2
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from httpx import AsyncClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import SessionFactory
from app.core.integrity import request_hash
from app.modules.integrity import app_attest
from app.modules.integrity.app_attest import (
    AAGUID_DEVELOPMENT,
    AAGUID_PRODUCTION,
    NONCE_EXTENSION_OID,
    AppAttestError,
    apple_root,
    verify_assertion,
    verify_attestation,
)
from app.modules.integrity.models import AppAttestKey
from tests.conftest import API, register

TEAM_ID = "ABCDE12345"
APP_ID = f"{TEAM_ID}.com.sportspot.app"
CHALLENGE = "c" * 43


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _certificate(
    subject: str,
    public_key: Any,
    issuer: str,
    signing_key: ec.EllipticCurvePrivateKey,
    *,
    ca: bool,
    extensions: list[x509.ExtensionType] = (),  # type: ignore[assignment]
) -> x509.Certificate:
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(subject))
        .issuer_name(_name(issuer))
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    for extension in extensions:
        builder = builder.add_extension(extension, critical=False)
    return builder.sign(signing_key, hashes.SHA384())


@dataclass
class FakeApple:
    """A stand-in for Apple: a root and intermediate CA that attest Secure Enclave keys."""

    root_key: ec.EllipticCurvePrivateKey
    root: x509.Certificate
    intermediate_key: ec.EllipticCurvePrivateKey
    intermediate: x509.Certificate

    @classmethod
    def create(cls) -> "FakeApple":
        root_key = ec.generate_private_key(ec.SECP384R1())
        root = _certificate(
            "Test App Attestation Root CA", root_key.public_key(), "Test App Attestation Root CA", root_key, ca=True
        )
        intermediate_key = ec.generate_private_key(ec.SECP384R1())
        intermediate = _certificate(
            "Test App Attestation CA 1",
            intermediate_key.public_key(),
            "Test App Attestation Root CA",
            root_key,
            ca=True,
        )
        return cls(root_key, root, intermediate_key, intermediate)

    def attest(
        self,
        device_key: ec.EllipticCurvePrivateKey,
        challenge: str = CHALLENGE,
        *,
        app_id: str = APP_ID,
        counter: int = 0,
        aaguid: bytes = AAGUID_PRODUCTION,
        credential_id: bytes | None = None,
        nonce: bytes | None = None,
        fmt: str = "apple-appattest",
    ) -> bytes:
        key_hash = hashlib.sha256(point(device_key)).digest()
        cred = credential_id if credential_id is not None else key_hash
        auth_data = (
            hashlib.sha256(app_id.encode()).digest()
            + bytes([0x40])
            + counter.to_bytes(4, "big")
            + aaguid
            + len(cred).to_bytes(2, "big")
            + cred
            + cbor2.dumps({1: 2, 3: -7})  # the COSE key; not used by the checks
        )
        if nonce is None:
            nonce = hashlib.sha256(auth_data + hashlib.sha256(challenge.encode()).digest()).digest()
        # SEQUENCE { [1] { OCTET STRING nonce } }
        extension_value = bytes([0x30, 0x24, 0xA1, 0x22, 0x04, 0x20]) + nonce
        leaf = _certificate(
            "leaf",
            device_key.public_key(),
            "Test App Attestation CA 1",
            self.intermediate_key,
            ca=False,
            extensions=[x509.UnrecognizedExtension(NONCE_EXTENSION_OID, extension_value)],
        )
        statement = {
            "fmt": fmt,
            "attStmt": {
                "x5c": [
                    leaf.public_bytes(serialization.Encoding.DER),
                    self.intermediate.public_bytes(serialization.Encoding.DER),
                ],
                "receipt": b"receipt",
            },
            "authData": auth_data,
        }
        return cbor2.dumps(statement)


def point(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def key_id(key: ec.EllipticCurvePrivateKey) -> str:
    return base64.b64encode(hashlib.sha256(point(key)).digest()).decode()


def public_der(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def assertion(key: ec.EllipticCurvePrivateKey, client_data: bytes, counter: int, *, app_id: str = APP_ID) -> bytes:
    """What DCAppAttestService.generateAssertion returns for clientDataHash = SHA-256(client_data)."""
    auth_data = hashlib.sha256(app_id.encode()).digest() + bytes([0x00]) + counter.to_bytes(4, "big")
    nonce = hashlib.sha256(auth_data + hashlib.sha256(client_data).digest()).digest()
    signature = key.sign(nonce, ec.ECDSA(hashes.SHA256()))
    return cbor2.dumps({"signature": signature, "authenticatorData": auth_data})


@pytest.fixture
def apple() -> Iterator[FakeApple]:
    fake = FakeApple.create()
    app_attest.set_apple_root(fake.root)
    yield fake
    app_attest.set_apple_root(None)


@pytest.fixture
def ios(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "apple_team_id", TEAM_ID)


# --- Attestation ---------------------------------------------------------------------------------


def _verify(apple: FakeApple, device: ec.EllipticCurvePrivateKey, attestation: bytes, **kw: Any) -> Any:
    args: dict[str, Any] = {
        "key_id": key_id(device),
        "attestation": attestation,
        "challenge": CHALLENGE,
        "app_id": APP_ID,
        "allow_development": False,
        "root": apple.root,
    } | kw
    return verify_attestation(**args)


def test_embedded_apple_root_is_apples_app_attestation_ca() -> None:
    root = x509.load_pem_x509_certificate(app_attest.APPLE_APP_ATTEST_ROOT_CA_PEM)
    assert root.subject.rfc4514_string() == "ST=California,O=Apple Inc.,CN=Apple App Attestation Root CA"
    assert root.fingerprint(hashes.SHA256()).hex() == (
        "1cb9823ba28ba6ad2d33a006941de2ae4f513ef1d4e831b9f7e0fa7b6242c932"
    )
    assert apple_root().subject == root.subject


def test_attestation_is_verified_like_apple_describes(apple: FakeApple) -> None:
    device = ec.generate_private_key(ec.SECP256R1())
    key = _verify(apple, device, apple.attest(device))
    assert key.key_id == key_id(device) and key.public_key == public_der(device) and not key.development

    other_device = ec.generate_private_key(ec.SECP256R1())
    impostor = FakeApple.create()
    cases = {
        "wrong_format": apple.attest(device, fmt="packed"),
        "nonce_mismatch": apple.attest(device, challenge="another-challenge"),
        "wrong_app": apple.attest(device, app_id="OTHERTEAM1.com.evil.app"),
        "counter_not_zero": apple.attest(device, counter=1),
        "wrong_environment": apple.attest(device, aaguid=AAGUID_DEVELOPMENT),
        "credential_mismatch": apple.attest(device, credential_id=b"\x01" * 32),
        "untrusted_certificate": impostor.attest(device),  # a chain that isn't Apple's
        "malformed_cbor": b"\xff\x00garbage",
    }
    for reason, attestation in cases.items():
        with pytest.raises(AppAttestError) as error:
            _verify(apple, device, attestation)
        assert error.value.reason == reason

    with pytest.raises(AppAttestError) as error:  # the key id names another key
        _verify(apple, device, apple.attest(device), key_id=key_id(other_device))
    assert error.value.reason == "key_id_mismatch"

    with pytest.raises(AppAttestError) as error:  # certificates expired / not yet valid
        _verify(apple, device, apple.attest(device), now=datetime.now(UTC) + timedelta(days=365))
    assert error.value.reason == "expired_certificate"

    development = _verify(apple, device, apple.attest(device, aaguid=AAGUID_DEVELOPMENT), allow_development=True)
    assert development.development


# --- Assertions ----------------------------------------------------------------------------------


def test_assertion_signature_counter_and_app() -> None:
    device = ec.generate_private_key(ec.SECP256R1())
    data = b"0123abcd" * 8
    args = {"client_data": data, "public_key": public_der(device), "app_id": APP_ID, "counter": 4}
    assert verify_assertion(assertion=assertion(device, data, 5), **args) == 5  # type: ignore[arg-type]

    cases = {
        "bad_signature": assertion(device, b"another request", 5),
        "replayed": assertion(device, data, 4),
        "wrong_app": assertion(device, data, 5, app_id="OTHERTEAM1.com.evil.app"),
        "malformed_assertion": cbor2.dumps({"signature": "x"}),
    }
    for reason, value in cases.items():
        with pytest.raises(AppAttestError) as error:
            verify_assertion(assertion=value, **args)  # type: ignore[arg-type]
        assert error.value.reason == reason

    stranger = ec.generate_private_key(ec.SECP256R1())
    with pytest.raises(AppAttestError) as error:
        verify_assertion(assertion=assertion(stranger, data, 5), **args)  # type: ignore[arg-type]
    assert error.value.reason == "bad_signature"


# --- Key registration API -------------------------------------------------------------------------


async def _register_key(client: AsyncClient, apple: FakeApple, device: ec.EllipticCurvePrivateKey) -> Any:
    challenge = (await client.post(f"{API}/integrity/app-attest/challenge")).json()["challenge"]
    return await client.post(
        f"{API}/integrity/app-attest/keys",
        json={
            "key_id": key_id(device),
            "attestation": base64.b64encode(apple.attest(device, challenge)).decode(),
            "challenge": challenge,
        },
    )


async def test_key_registration(client: AsyncClient, apple: FakeApple, ios: None) -> None:
    device = ec.generate_private_key(ec.SECP256R1())
    resp = await _register_key(client, apple, device)
    assert resp.status_code == 204, resp.text
    async with SessionFactory() as session:
        stored = await session.scalar(select(AppAttestKey).where(AppAttestKey.key_id == key_id(device)))
    assert stored is not None and stored.public_key == public_der(device) and stored.sign_count == 0

    # A challenge is good for one attempt only, and only challenges we issued count.
    challenge = (await client.post(f"{API}/integrity/app-attest/challenge")).json()["challenge"]
    assert len(challenge) == 43
    other = ec.generate_private_key(ec.SECP256R1())
    body = {
        "key_id": key_id(other),
        "attestation": base64.b64encode(apple.attest(other, challenge)).decode(),
        "challenge": challenge,
    }
    assert (await client.post(f"{API}/integrity/app-attest/keys", json=body)).status_code == 204
    reused = await client.post(f"{API}/integrity/app-attest/keys", json=body)
    assert reused.status_code == 400 and reused.json()["error"]["code"] == "invalid_challenge"
    made_up = await client.post(f"{API}/integrity/app-attest/keys", json={**body, "challenge": "x" * 43})
    assert made_up.status_code == 400 and made_up.json()["error"]["code"] == "invalid_challenge"

    # A forged attestation burns its challenge and is refused.
    challenge = (await client.post(f"{API}/integrity/app-attest/challenge")).json()["challenge"]
    forged = FakeApple.create().attest(other, challenge)
    resp = await client.post(
        f"{API}/integrity/app-attest/keys",
        json={"key_id": key_id(other), "attestation": base64.b64encode(forged).decode(), "challenge": challenge},
    )
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_attestation"


async def test_key_registration_needs_a_team_id(client: AsyncClient) -> None:
    resp = await client.post(f"{API}/integrity/app-attest/challenge")
    assert resp.status_code == 503 and resp.json()["error"]["code"] == "app_attest_unavailable"


async def test_challenges_are_rate_limited(client: AsyncClient, ios: None) -> None:
    codes = [(await client.post(f"{API}/integrity/app-attest/challenge")).status_code for _ in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429


# --- The integrity header on protected endpoints --------------------------------------------------


@pytest.fixture
def enforce(monkeypatch: pytest.MonkeyPatch) -> Any:
    return lambda: monkeypatch.setattr(get_settings(), "play_integrity_mode", "enforce")


async def _insert_key(device: ec.EllipticCurvePrivateKey, *, development: bool = False) -> None:
    async with SessionFactory() as session, session.begin():
        session.add(
            AppAttestKey(key_id=key_id(device), public_key=public_der(device), sign_count=0, development=development)
        )


def _login_body(email: str) -> bytes:
    return f'{{"email":"{email}","password":"Secret123"}}'.encode()


async def _login(client: AsyncClient, email: str, token: str | None) -> Any:
    headers = {"Content-Type": "application/json"} | ({"X-Integrity-Token": token} if token else {})
    return await client.post(f"{API}/auth/login", headers=headers, content=_login_body(email))


def _token(device: ec.EllipticCurvePrivateKey, client_data: bytes, counter: int) -> str:
    return f"ios.{key_id(device)}.{base64.b64encode(assertion(device, client_data, counter)).decode()}"


async def test_enforce_mode_accepts_genuine_ios_requests_once(client: AsyncClient, ios: None, enforce: Any) -> None:
    player = await register(client)
    enforce()
    device = ec.generate_private_key(ec.SECP256R1())
    await _insert_key(device)
    signed = request_hash("POST", f"{API}/auth/login", _login_body(player["email"])).encode()

    first = _token(device, signed, 1)
    resp = await _login(client, player["email"], first)
    assert resp.status_code == 200, resp.text
    replay = await _login(client, player["email"], first)
    assert replay.status_code == 403 and replay.json()["error"]["code"] == "integrity_failed"
    assert "App Store" in replay.json()["error"]["message"]

    # Signed for another request (another email): refused even with a fresh counter.
    other = request_hash("POST", f"{API}/auth/login", _login_body("someone@example.com")).encode()
    assert (await _login(client, player["email"], _token(device, other, 2))).status_code == 403
    # A key we never attested, and junk.
    stranger = ec.generate_private_key(ec.SECP256R1())
    assert (await _login(client, player["email"], _token(stranger, signed, 1))).status_code == 403
    assert (await _login(client, player["email"], "ios.nonsense")).status_code == 403
    assert (await _login(client, player["email"], f"ios.{key_id(device)}.!!!")).status_code == 403

    assert (await _login(client, player["email"], _token(device, signed, 7))).status_code == 200
    async with SessionFactory() as session:
        stored = await session.get(AppAttestKey, key_id(device))
    assert stored is not None and stored.sign_count == 7 and stored.last_used_at is not None


async def test_development_keys_need_development_allowed(
    client: AsyncClient, ios: None, enforce: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    player = await register(client)
    enforce()
    device = ec.generate_private_key(ec.SECP256R1())
    await _insert_key(device, development=True)
    signed = request_hash("POST", f"{API}/auth/login", _login_body(player["email"])).encode()
    assert (await _login(client, player["email"], _token(device, signed, 1))).status_code == 403
    monkeypatch.setattr(get_settings(), "app_attest_allow_development", True)
    assert (await _login(client, player["email"], _token(device, signed, 1))).status_code == 200


async def test_ios_proofs_are_let_through_until_a_team_id_is_set(client: AsyncClient, enforce: Any) -> None:
    player = await register(client)
    enforce()
    device = ec.generate_private_key(ec.SECP256R1())
    signed = request_hash("POST", f"{API}/auth/login", _login_body(player["email"])).encode()
    assert (await _login(client, player["email"], _token(device, signed, 1))).status_code == 200
    # Without any proof the mode still decides.
    assert (await _login(client, player["email"], None)).status_code == 403


def test_request_hash_matches_the_ios_client() -> None:
    # The vector AppAttestProvider.requestHash must produce too (same as the Android client's).
    assert request_hash("POST", "/api/v1/auth/login", b'{"email":"a@b.co"}') == (
        "f875e1d435ade8b44c572af44bd56ecfeeaa334fac540aa3dab0d53bdeac20c6"
    )
