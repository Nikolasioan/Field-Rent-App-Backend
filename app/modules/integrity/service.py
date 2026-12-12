"""Registering attested keys and checking request assertions against them."""

import base64
import binascii
import logging

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import SessionFactory
from app.core.errors import AppError, Conflict, ServiceUnavailable
from app.core.integrity import IntegrityUnavailable
from app.core.time import utcnow
from app.modules.integrity.app_attest import AppAttestError, verify_assertion, verify_attestation
from app.modules.integrity.challenges import get_challenge_store
from app.modules.integrity.models import AppAttestKey
from app.modules.integrity.schemas import AttestKeyIn

logger = logging.getLogger(__name__)


class InvalidAttestation(AppError):
    code = "invalid_attestation"
    message = "This device couldn't be verified."


def _app_id() -> str:
    app_id = get_settings().ios_app_id
    if app_id is None:
        raise ServiceUnavailable("App Attest isn't configured on this server", code="app_attest_unavailable")
    return app_id


async def issue_challenge() -> str:
    _app_id()
    return await get_challenge_store().issue()


async def register_key(session: AsyncSession, data: AttestKeyIn, ip: str) -> None:
    settings = get_settings()
    app_id = _app_id()
    # Used up first, whatever happens next: a challenge is good for one attempt only.
    if not await get_challenge_store().consume(data.challenge):
        raise InvalidAttestation("The challenge expired or was already used.", code="invalid_challenge")
    try:
        attestation = base64.b64decode(data.attestation, validate=True)
        key = verify_attestation(
            key_id=data.key_id,
            attestation=attestation,
            challenge=data.challenge,
            app_id=app_id,
            allow_development=settings.app_attest_allow_development,
        )
    except (binascii.Error, ValueError, AppAttestError) as exc:
        reason = exc.reason if isinstance(exc, AppAttestError) else "malformed_attestation"
        logger.warning("App Attest attestation rejected: reason=%s ip=%s", reason, ip)
        raise InvalidAttestation() from exc

    await session.execute(
        insert(AppAttestKey)
        .values(key_id=key.key_id, public_key=key.public_key, development=key.development, sign_count=0)
        .on_conflict_do_nothing(index_elements=[AppAttestKey.key_id])
    )
    stored = await session.get(AppAttestKey, key.key_id)
    if stored is None or stored.public_key != key.public_key:  # can't happen: the id is the key's hash
        raise Conflict("This key is already registered.", code="key_already_registered")


class AppAttestAssertionVerifier:
    """Checks `X-Integrity-Token: ios.<keyId>.<assertion>` for RequireIntegrity."""

    async def verify(self, key_id: str, assertion: bytes, client_data: bytes) -> str | None:
        settings = get_settings()
        app_id = settings.ios_app_id
        if app_id is None:
            raise IntegrityUnavailable("APPLE_TEAM_ID is not set")
        async with SessionFactory() as session, session.begin():
            key = await session.get(AppAttestKey, key_id)
            if key is None:
                return "unknown_key"
            if key.development and not settings.app_attest_allow_development:
                return "wrong_environment"
            try:
                counter = verify_assertion(
                    assertion=assertion,
                    client_data=client_data,
                    public_key=key.public_key,
                    app_id=app_id,
                    counter=key.sign_count,
                )
            except AppAttestError as exc:
                return exc.reason
            # Conditional, so two requests racing with the same assertion can't both pass.
            result = await session.execute(
                update(AppAttestKey)
                .where(AppAttestKey.key_id == key_id, AppAttestKey.sign_count < counter)
                .values(sign_count=counter, last_used_at=utcnow())
            )
            if result.rowcount != 1:  # type: ignore[attr-defined]
                return "replayed"
        return None
