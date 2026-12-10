"""Push devices, notification settings and the notification inbox (which is also the delivery
queue: rows are written in the same transaction as the change they announce)."""

import uuid
from datetime import datetime, time
from enum import StrEnum
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, SmallInteger, String, Time, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.types import pg_enum


class PushDevice(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """An app install that can receive pushes (its Firebase Cloud Messaging registration token).

    Bound to the sign-in session that registered it: signing that device out (or every device)
    removes it, so a signed-out phone stops receiving someone's notifications immediately."""

    __tablename__ = "push_devices"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token: Mapped[str] = mapped_column(String(512), unique=True)
    session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)  # refresh-token family
    platform: Mapped[str] = mapped_column(String(16), default="android")
    app_version: Mapped[str | None] = mapped_column(String(32))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NotificationSettings(Base):
    """Per-person choices. A missing row means the defaults."""

    __tablename__ = "notification_settings"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    disabled_categories: Mapped[list[str]] = mapped_column(ARRAY(String(24)), default=list, server_default="{}")
    quiet_hours_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    quiet_start: Mapped[time] = mapped_column(Time, default=time(23, 0), server_default="23:00")
    quiet_end: Mapped[time] = mapped_column(Time, default=time(8, 0), server_default="08:00")
    # IANA time zone of the person's phone, updated whenever the app registers for pushes.
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Athens", server_default="Europe/Athens")
    # When the person last opened the inbox: the bell counts only what arrived after that, so
    # looking clears the badge while the entries themselves stay unread until opened.
    inbox_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeliveryStatus(StrEnum):
    PENDING = "pending"  # waiting for its time (batch window, quiet hours, retry)
    SENDING = "sending"  # claimed by a worker
    SENT = "sent"  # pushed to at least one device, and in the inbox
    STORED = "stored"  # in the inbox without a push (category off, cap reached, no device)
    EXPIRED = "expired"  # no longer relevant by the time it could be sent
    CANCELLED = "cancelled"  # what it announced was undone (booking cancelled, result removed)


VISIBLE_STATUSES = (DeliveryStatus.SENT, DeliveryStatus.STORED)


class Notification(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        # The same event never notifies the same person twice (scheduler runs on several workers).
        UniqueConstraint("user_id", "dedup_key", name="uq_notifications_user_dedup"),
        # At most one open batch per person and subject: new items join it instead.
        Index(
            "uq_notifications_open_batch",
            "user_id",
            "batch_key",
            unique=True,
            postgresql_where=text("status = 'pending' AND batch_key IS NOT NULL"),
        ),
        Index("ix_notifications_due", "deliver_after", postgresql_where=text("status IN ('pending', 'sending')")),
        Index("ix_notifications_user_delivered", "user_id", "delivered_at"),
        Index("ix_notifications_ref", "ref", postgresql_where=text("status = 'pending'")),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(40))
    category: Mapped[str] = mapped_column(String(24))
    # Everything needed to word the notification and open the right screen (a snapshot: names and
    # times as they were when it happened).
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    ref: Mapped[str | None] = mapped_column(String(80))  # "booking:<id>", "match:<id>": to cancel pending ones
    dedup_key: Mapped[str | None] = mapped_column(String(120))
    batch_key: Mapped[str | None] = mapped_column(String(120))

    status: Mapped[DeliveryStatus] = mapped_column(
        pg_enum(DeliveryStatus, "notification_status"), default=DeliveryStatus.PENDING
    )
    deliver_after: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0)

    # Worded once, in the person's language, when delivered; the inbox shows exactly what was sent.
    title: Mapped[str | None] = mapped_column(String(200))
    body: Mapped[str | None] = mapped_column(String(600))
    link: Mapped[str | None] = mapped_column(String(200))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
