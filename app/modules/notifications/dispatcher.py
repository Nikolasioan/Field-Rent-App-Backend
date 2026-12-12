"""Delivering due notifications.

Runs right after a request commits (for instant pushes) and every minute from the background loop
(for batched, deferred and retried ones). Several API workers can run it at once: each claims rows
with ``FOR UPDATE SKIP LOCKED`` so a notification is handled by exactly one worker.

For each notification, in order:
1. Gone stale (a reminder after the game started) → EXPIRED, not shown.
2. Not allowed yet (quiet hours, low priority at night) → moved to the next allowed moment.
3. No longer true (the booking was cancelled, the result cleared) → CANCELLED, not shown; otherwise
   its details are refreshed (see ``freshness.py``).
4. Worded in the person's language and added to their inbox.
5. Pushed to their devices, unless the category is off, they have no device, or the hourly or
   daily cap is reached (then it's only in the inbox, STORED).
"""

import logging
import uuid
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import SessionFactory
from app.core.time import utcnow
from app.modules.notifications.catalog import ALWAYS_ON, SPECS, NotificationType, Urgency
from app.modules.notifications.freshness import refresh
from app.modules.notifications.messages import render
from app.modules.notifications.models import DeliveryStatus, Notification, NotificationSettings, PushDevice
from app.modules.notifications.policy import QuietHours, next_delivery_time, zone
from app.modules.notifications.push import PushMessage, SendResult, get_push_provider
from app.modules.notifications.service import push_tag
from app.modules.users.models import User

logger = logging.getLogger(__name__)

_BATCH = 100
_STUCK_AFTER = timedelta(minutes=5)  # a worker died mid-send: let another one retry
_MAX_ATTEMPTS = 5
_DEFAULT_TTL = timedelta(days=2)
DEFAULT_QUIET = QuietHours(enabled=True, start=time(23, 0), end=time(8, 0))


async def _claim(limit: int) -> list[uuid.UUID]:
    now = utcnow()
    async with SessionFactory() as session, session.begin():
        ids = (
            await session.scalars(
                select(Notification.id)
                .where(
                    or_(
                        (Notification.status == DeliveryStatus.PENDING) & (Notification.deliver_after <= now),
                        (Notification.status == DeliveryStatus.SENDING)
                        & (Notification.claimed_at < now - _STUCK_AFTER),
                    )
                )
                .order_by(Notification.deliver_after)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).all()
        if ids:
            await session.execute(
                update(Notification)
                .where(Notification.id.in_(ids))
                .values(status=DeliveryStatus.SENDING, claimed_at=now)
            )
    return list(ids)


async def dispatch_due(limit: int = _BATCH) -> int:
    """Deliver what is due. Returns how many notifications were handled."""
    handled = 0
    while True:
        ids = await _claim(limit)
        for notification_id in ids:
            try:
                await _deliver(notification_id)
            except Exception:
                logger.exception("Delivering notification %s failed", notification_id)
        handled += len(ids)
        if len(ids) < limit:
            return handled


async def _pushes_since(session: AsyncSession, user_id: uuid.UUID, since: datetime, urgency: Urgency) -> int:
    types = [t.value for t, spec in SPECS.items() if spec.urgency is urgency]
    count = await session.scalar(
        select(func.count()).where(
            Notification.user_id == user_id, Notification.pushed_at >= since, Notification.type.in_(types)
        )
    )
    return count or 0


async def _over_cap(session: AsyncSession, user_id: uuid.UUID, urgency: Urgency, now: datetime) -> bool:
    if urgency is Urgency.CRITICAL:
        return False
    settings = get_settings()
    hourly = await _pushes_since(session, user_id, now - timedelta(hours=1), Urgency.HIGH)
    hourly += await _pushes_since(session, user_id, now - timedelta(hours=1), Urgency.LOW)
    if hourly >= settings.push_hourly_cap:
        return True
    if urgency is Urgency.LOW:
        return await _pushes_since(session, user_id, now - timedelta(days=1), Urgency.LOW) >= (
            settings.push_daily_low_priority_cap
        )
    return False


async def _deliver(notification_id: uuid.UUID) -> None:
    async with SessionFactory() as session, session.begin():
        n = await session.get(Notification, notification_id, with_for_update=True)
        if n is None or n.status is not DeliveryStatus.SENDING:
            return
        now = utcnow()
        kind = NotificationType(n.type)
        spec = SPECS[kind]
        user = await session.get(User, n.user_id)
        if user is None or not user.is_active:
            n.status = DeliveryStatus.CANCELLED
            return
        if n.expires_at is not None and n.expires_at <= now:
            n.status = DeliveryStatus.EXPIRED
            return

        prefs = await session.get(NotificationSettings, n.user_id)
        tz = zone(prefs.timezone if prefs else None)
        quiet = QuietHours(prefs.quiet_hours_enabled, prefs.quiet_start, prefs.quiet_end) if prefs else DEFAULT_QUIET
        allowed_at = next_delivery_time(now, spec, quiet, tz)
        if allowed_at > now:
            if n.expires_at is not None and allowed_at >= n.expires_at:
                n.status = DeliveryStatus.EXPIRED
            else:
                n.status, n.deliver_after = DeliveryStatus.PENDING, allowed_at
            return

        if n.title is None:
            fresh = await refresh(session, n)
            if fresh is None:  # no longer true (booking cancelled, result cleared...): never shown
                n.status = DeliveryStatus.CANCELLED
                return
            n.data = fresh
            rendered = render(kind, n.data, user.locale, now)
            n.title, n.body, n.link = rendered.title, rendered.body, rendered.link
        n.delivered_at = n.delivered_at or now

        category_on = spec.category in ALWAYS_ON or not prefs or spec.category.value not in prefs.disabled_categories
        devices = (
            (await session.scalars(select(PushDevice).where(PushDevice.user_id == n.user_id))).all()
            if category_on
            else []
        )
        if not devices or await _over_cap(session, n.user_id, spec.urgency, now):
            n.status = DeliveryStatus.STORED
            return

        ttl = (n.expires_at - now) if n.expires_at else _DEFAULT_TTL
        message_data = {
            "id": str(n.id),
            "type": n.type,
            "category": n.category,
            "title": n.title or "",
            "body": n.body or "",
            "link": n.link or "",
            "tag": push_tag(n),
            "sent_at": now.astimezone(UTC).isoformat(),
        }
        provider = get_push_provider()
        results: list[SendResult] = []
        for device in devices:
            result = await provider.send(
                PushMessage(
                    token=device.token,
                    data=message_data,
                    high_priority=spec.urgency is not Urgency.LOW,
                    ttl_seconds=int(ttl.total_seconds()),
                    collapse_key=n.ref,
                    platform=device.platform,
                )
            )
            results.append(result)
            if result is SendResult.INVALID_TOKEN:
                await session.delete(device)

        if SendResult.OK in results:
            n.status, n.pushed_at = DeliveryStatus.SENT, now
        elif SendResult.RETRY in results and n.attempts + 1 < _MAX_ATTEMPTS:
            n.attempts += 1
            n.status = DeliveryStatus.PENDING
            n.deliver_after = now + timedelta(minutes=2**n.attempts)  # 2, 4, 8, 16 minutes
        else:
            n.status = DeliveryStatus.STORED


async def purge_old_notifications() -> int:
    """Housekeeping: inbox history older than the retention period, and leftovers never shown."""
    now = utcnow()
    keep = timedelta(days=get_settings().notification_retention_days)
    async with SessionFactory() as session, session.begin():
        result = await session.execute(
            delete(Notification).where(
                or_(
                    Notification.created_at < now - keep,
                    Notification.status.in_([DeliveryStatus.EXPIRED, DeliveryStatus.CANCELLED])
                    & (Notification.updated_at < now - timedelta(days=7)),
                )
            )
        )
        # Installs that haven't opened the app in months: their tokens are almost certainly dead.
        await session.execute(delete(PushDevice).where(PushDevice.last_seen_at < now - timedelta(days=60)))
    return int(result.rowcount)  # type: ignore[attr-defined]
