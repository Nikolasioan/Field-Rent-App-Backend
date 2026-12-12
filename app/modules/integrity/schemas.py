from typing import Annotated

from pydantic import StringConstraints

from app.core.schemas import RequestModel, ResponseModel

# base64 of a SHA-256 (44 characters), as DCAppAttestService hands it to the app.
KeyId = Annotated[str, StringConstraints(min_length=44, max_length=44, pattern=r"^[A-Za-z0-9+/]{43}=$")]
# base64url of 32 random bytes, as issued by the challenge endpoint.
Challenge = Annotated[str, StringConstraints(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_\-]{43}$")]
# A CBOR attestation object (a certificate chain and a receipt): a few KB, base64.
Attestation = Annotated[str, StringConstraints(min_length=100, max_length=16_384, pattern=r"^[A-Za-z0-9+/]+={0,2}$")]


class ChallengeOut(ResponseModel):
    challenge: str


class AttestKeyIn(RequestModel):
    key_id: KeyId
    attestation: Attestation
    challenge: Challenge
