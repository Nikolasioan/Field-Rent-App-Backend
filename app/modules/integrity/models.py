"""Attested App Attest keys: one per iOS app install."""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, LargeBinary, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class AppAttestKey(TimestampMixin, Base):
    """A Secure Enclave key that Apple attested as belonging to our app on a genuine device.

    Not tied to an account: the proof is needed before sign-up and sign-in. `sign_count` is the
    highest assertion counter seen; an assertion must exceed it, so none can be used twice."""

    __tablename__ = "app_attest_keys"

    key_id: Mapped[str] = mapped_column(String(64), primary_key=True)  # base64 SHA-256 of the public key
    public_key: Mapped[bytes] = mapped_column(LargeBinary)  # DER SubjectPublicKeyInfo (P-256)
    sign_count: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    development: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
