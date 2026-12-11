"""Creating notifications, and the person's devices, settings and inbox.

Other modules call :func:`notify` (usually through ``events.py``) inside their own transaction, so
a notification exists if and only if the change it announces was committed. Delivery happens right
after the commit (or later, see ``dispatcher.py``).
"""

import uuid
from collections.abc import Iterable
from datetime import datetime, time, timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.after_commit import after_commit
from app.core.errors import NotFound
from app.core.schemas import Page, PageParams
from app.core.time import utcnow
from app.modules.notifications.catalog import (
    ALWAYS_ON,
    OWNER_CATEGORIES,
    PLAYER_CATEGORIES,
    SPECS,
    Category,
    NotificationType,
)
from app.modules.notifications.models import (
    VISIBLE_STATUSES,
    DeliveryStatus,
    Notification,
    NotificationSettings,
    PushDevice,
)
from app.modules.notifications.policy import zone
from app.modules.notifications.schemas import (
    CategorySetting,
    DeviceIn,
    NotificationOut,
    NotificationSettingsIn,
    NotificationSettingsOut,
)
from app.modules.users.models import User

MAX_DEVICES_PER_USER = 10


# --- Creating notifications -----------------------------------------------------------------------


def push_tag(n: Notification) -> str:
    """A later push about the same booking replaces the earlier one on the phone: "booking
    cancelled" takes the place of "new booking" instead of sitting next to it."""
    if n.ref:
        return n.ref
    items = n.data.get("items")
    if isinstance(items, list) and len(items) == 1 and items[0].get("booking_id"):
        return f"booking:{items[0]['booking_id']}"
    return str(n.id)


def _kick(session: AsyncSession) -> None:
    from app.modules.notifications.dispatcher import dispatch_due

    after_commit(session, "push", dispatch_due)


async def notify(
    session: AsyncSession,
    user_ids: uuid.UUID | Iterable[uuid.UUID],
    kind: NotificationType,
    data: dict[str, Any],
    *,
    ref: str | None = None,
    dedup_key: str | None = None,
    batch_key: str | None = None,
    item_key: str = "match_id",
    expires_at: datetime | None = None,
    deliver_after: datetime | None = None,
) -> None:
    """Queue a notification for one or more people.

    - ``dedup_key``: the same event never reaches the same person twice.
    - ``batch_key`` (types with a batch window): while a notification with that key is still
      waiting, new ``data["items"]`` join it (replacing an item with the same ``item_key``), so ten
      results entered in a row become one "10 new results" notification.
    - ``ref``: lets :func:`cancel_pending` withdraw it if what it announces is undone.
    """
    recipients = [user_ids] if isinstance(user_ids, uuid.UUID) else list(dict.fromkeys(user_ids))
    if not recipients:
        return
    spec = SPECS[kind]
    now = utcnow()
    for user_id in recipients:
        when = deliver_after or now + timedelta(seconds=spec.batch_seconds)
        if spec.throttle_seconds and batch_key is not None and deliver_after is None:
            when = await _throttled_time(session, user_id, batch_key, now, spec.throttle_seconds)
        row = {
            "user_id": user_id,
            "type": kind.value,
            "category": spec.category.value,
            "data": data,
            "ref": ref,
            "dedup_key": dedup_key,
            "batch_key": batch_key,
            "status": DeliveryStatus.PENDING,
            "deliver_after": when,
            "expires_at": expires_at,
            "attempts": 0,
        }
        if await _insert(session, row) or batch_key is None:
            continue  # queued, or a duplicate of something already queued or sent
        if not await _merge_into_batch(session, user_id, batch_key, data, item_key, expires_at):
            # The waiting batch was claimed for sending a moment ago: this starts the next one.
            row["deliver_after"] = now + timedelta(seconds=spec.throttle_seconds or spec.batch_seconds)
            await _insert(session, row)
    _kick(session)


async def _insert(session: AsyncSession, row: dict[str, Any]) -> bool:
    """False when a unique key says it's already there (same dedup key, or a waiting batch)."""
    inserted = await session.scalar(
        insert(Notification).values(id=uuid.uuid4(), **row).on_conflict_do_nothing().returning(Notification.id)
    )
    return inserted is not None


async def _throttled_time(
    session: AsyncSession, user_id: uuid.UUID, batch_key: str, now: datetime, window_seconds: int
) -> datetime:
    """Now, unless one of the same kind went out within the window: then when the window ends.

    One a worker is sending right now counts as gone out (from when it was claimed), or the next
    one could slip through before the first is marked delivered.
    """
    window = timedelta(seconds=window_seconds)
    went_out = func.coalesce(Notification.delivered_at, Notification.claimed_at)
    last = await session.scalar(
        select(func.max(went_out)).where(
            Notification.user_id == user_id,
            Notification.batch_key == batch_key,
            Notification.status.in_((*VISIBLE_STATUSES, DeliveryStatus.SENDING)),
            went_out > now - window,
        )
    )
    return last + window if last is not None else now


async def announced(
    session: AsyncSession, kind: NotificationType, item_key: str, item_id: str, user_id: uuid.UUID | None = None
) -> bool:
    """Whether someone (or ``user_id``) was already told about this item, on its own or in a batch."""
    query = select(Notification.id).where(
        Notification.type == kind.value,
        Notification.status.in_(VISIBLE_STATUSES),
        or_(
            Notification.data.contains({item_key: item_id}),
            Notification.data.contains({"items": [{item_key: item_id}]}),
        ),
    )
    if user_id is not None:
        query = query.where(Notification.user_id == user_id)
    return await session.scalar(query.limit(1)) is not None


async def _merge_into_batch(
    session: AsyncSession,
    user_id: uuid.UUID,
    batch_key: str,
    data: dict[str, Any],
    item_key: str,
    expires_at: datetime | None,
) -> bool:
    """Adds the items to the waiting batch. False if there is no waiting batch (any more)."""
    pending = await session.scalar(
        select(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.batch_key == batch_key,
            Notification.status == DeliveryStatus.PENDING,
        )
        .with_for_update()
    )
    if pending is None:
        return False
    items: list[dict[str, Any]] = list(pending.data.get("items", []))
    for item in data.get("items", []):
        items = [i for i in items if i.get(item_key) != item.get(item_key)] + [item]
    pending.data = {**data, "items": items}
    if expires_at is not None and (pending.expires_at is None or expires_at > pending.expires_at):
        pending.expires_at = expires_at
    return True


async def cancel_pending(session: AsyncSession, ref: str, types: Iterable[NotificationType] | None = None) -> None:
    """Withdraw notifications that haven't been delivered yet (a reminder for a cancelled booking)."""
    stmt = update(Notification).where(Notification.ref == ref, Notification.status == DeliveryStatus.PENDING)
    if types is not None:
        stmt = stmt.where(Notification.type.in_([t.value for t in types]))
    await session.execute(stmt.values(status=DeliveryStatus.CANCELLED))


async def withdraw_batch_item(session: AsyncSession, batch_key_prefix: str, item_id: str, item_key: str) -> None:
    """Remove one item from waiting batches (a result that was entered by mistake and cleared)."""
    pending = (
        await session.scalars(
            select(Notification)
            .where(
                Notification.batch_key == batch_key_prefix,
                Notification.status == DeliveryStatus.PENDING,
            )
            .with_for_update()
        )
    ).all()
    for notification in pending:
        items = [i for i in notification.data.get("items", []) if i.get(item_key) != item_id]
        if items:
            notification.data = {**notification.data, "items": items}
        else:
            notification.status = DeliveryStatus.CANCELLED


# --- Devices --------------------------------------------------------------------------------------


async def register_device(
    session: AsyncSession, user: User, session_id: uuid.UUID | None, data: DeviceIn, locale: str
) -> None:
    """Upsert this install's push token. A token belongs to one install: if someone else was signed
    in on this phone before, the token moves to the current account."""
    now = utcnow()
    # Insert-or-keep first, so the app registering the same token twice at once (start-up and a
    # token refresh) can't collide on the unique token.
    await session.execute(
        insert(PushDevice)
        .values(id=uuid.uuid4(), token=data.token, user_id=user.id, last_seen_at=now, platform=data.platform)
        .on_conflict_do_nothing(index_elements=[PushDevice.token])
    )
    device = await session.scalar(select(PushDevice).where(PushDevice.token == data.token).with_for_update())
    assert device is not None
    device.user_id = user.id
    device.session_id = session_id
    device.platform = data.platform
    device.app_version = data.app_version
    device.last_seen_at = now
    user.locale = locale  # notifications follow the app's current language

    settings = await _settings_row(session, user.id, create=True)
    if data.timezone:
        settings.timezone = zone(data.timezone).key
    await session.flush()

    # Keep the most recently used installs only.
    stale = (
        await session.scalars(
            select(PushDevice.id)
            .where(PushDevice.user_id == user.id)
            .order_by(PushDevice.last_seen_at.desc())
            .offset(MAX_DEVICES_PER_USER)
        )
    ).all()
    if stale:
        await session.execute(delete(PushDevice).where(PushDevice.id.in_(stale)))


async def unregister_device(session: AsyncSession, user: User, token: str) -> None:
    await session.execute(delete(PushDevice).where(PushDevice.user_id == user.id, PushDevice.token == token))


async def unbind_session_devices(
    session: AsyncSession, *, user_id: uuid.UUID | None = None, session_id: uuid.UUID | None = None
) -> None:
    """Called when sessions end: a signed-out device must stop receiving the account's pushes."""
    if session_id is not None:
        await session.execute(delete(PushDevice).where(PushDevice.session_id == session_id))
    elif user_id is not None:
        await session.execute(delete(PushDevice).where(PushDevice.user_id == user_id))


# --- Settings -------------------------------------------------------------------------------------


async def _settings_row(session: AsyncSession, user_id: uuid.UUID, *, create: bool) -> NotificationSettings:
    row = await session.get(NotificationSettings, user_id)
    if row is None:
        row = NotificationSettings(
            user_id=user_id,
            disabled_categories=[],
            quiet_hours_enabled=True,
            quiet_start=time(23, 0),
            quiet_end=time(8, 0),
            timezone="Europe/Athens",
        )
        if create:
            session.add(row)
    return row


def _categories_for(user: User) -> tuple[Category, ...]:
    # Owners can play too (and follow leagues), so they see both sets.
    return (
        (*OWNER_CATEGORIES, *PLAYER_CATEGORIES, Category.ACCOUNT)
        if user.is_owner
        else (
            *PLAYER_CATEGORIES,
            Category.ACCOUNT,
        )
    )


def _settings_out(user: User, row: NotificationSettings) -> NotificationSettingsOut:
    disabled = set(row.disabled_categories)
    return NotificationSettingsOut(
        categories=[
            CategorySetting(category=c, enabled=c in ALWAYS_ON or c.value not in disabled, locked=c in ALWAYS_ON)
            for c in _categories_for(user)
        ],
        quiet_hours_enabled=row.quiet_hours_enabled,
        quiet_start=row.quiet_start.strftime("%H:%M"),
        quiet_end=row.quiet_end.strftime("%H:%M"),
        timezone=row.timezone,
    )


async def get_settings_for(session: AsyncSession, user: User) -> NotificationSettingsOut:
    return _settings_out(user, await _settings_row(session, user.id, create=False))


async def update_settings(session: AsyncSession, user: User, data: NotificationSettingsIn) -> NotificationSettingsOut:
    row = await _settings_row(session, user.id, create=True)
    if data.categories is not None:
        disabled = set(row.disabled_categories)
        for category, enabled in data.categories.items():
            if category in ALWAYS_ON:
                continue  # security alerts can't be turned off
            (disabled.discard if enabled else disabled.add)(category.value)
        row.disabled_categories = sorted(disabled)
    if data.quiet_hours_enabled is not None:
        row.quiet_hours_enabled = data.quiet_hours_enabled
    if data.quiet_start is not None:
        row.quiet_start = data.quiet_start
    if data.quiet_end is not None:
        row.quiet_end = data.quiet_end
    await session.flush()
    return _settings_out(user, row)


# --- Inbox ----------------------------------------------------------------------------------------


def _out(n: Notification) -> NotificationOut:
    return NotificationOut(
        id=n.id,
        type=n.type,
        category=n.category,
        title=n.title or "",
        body=n.body or "",
        link=n.link,
        created_at=n.delivered_at or n.created_at,
        read=n.read_at is not None,
        tag=push_tag(n),
    )


def _visible(user: User) -> Any:
    return (Notification.user_id == user.id) & Notification.status.in_(VISIBLE_STATUSES)


async def inbox(session: AsyncSession, user: User, paging: PageParams) -> Page[NotificationOut]:
    total = await session.scalar(select(func.count()).where(_visible(user))) or 0
    rows = (
        await session.scalars(
            select(Notification)
            .where(_visible(user))
            .order_by(Notification.delivered_at.desc(), Notification.id)
            .limit(paging.page_size)
            .offset(paging.offset)
        )
    ).all()
    return Page(items=[_out(n) for n in rows], total=total, page=paging.page, page_size=paging.page_size)


async def unread_count(session: AsyncSession, user: User) -> tuple[int, int]:
    """(unread, unseen): unseen ones arrived since the inbox was last opened, for the bell badge."""
    seen_at = await session.scalar(
        select(NotificationSettings.inbox_seen_at).where(NotificationSettings.user_id == user.id)
    )
    unread = _visible(user) & Notification.read_at.is_(None)
    unseen = unread if seen_at is None else unread & (Notification.delivered_at > seen_at)
    counts = (
        await session.execute(select(func.count().filter(unread), func.count().filter(unseen)).where(_visible(user)))
    ).one()
    return int(counts[0]), int(counts[1])


async def mark_seen(session: AsyncSession, user: User) -> None:
    """The person opened the inbox: clear the bell badge (entries stay unread until opened)."""
    row = await _settings_row(session, user.id, create=True)
    row.inbox_seen_at = utcnow()


async def mark_read(session: AsyncSession, user: User, notification_id: uuid.UUID) -> None:
    result = await session.execute(
        update(Notification)
        .where(_visible(user), Notification.id == notification_id)
        .values(read_at=func.coalesce(Notification.read_at, utcnow()))
    )
    if result.rowcount == 0:  # type: ignore[attr-defined]
        raise NotFound("Notification not found")


async def mark_all_read(session: AsyncSession, user: User) -> None:
    await session.execute(
        update(Notification).where(_visible(user), Notification.read_at.is_(None)).values(read_at=utcnow())
    )


async def forget_user(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Account deletion: drop the inbox, devices, settings and follows."""
    from app.modules.leagues.models import LeagueFollow, TeamFollow

    for model in (Notification, PushDevice, NotificationSettings, LeagueFollow, TeamFollow):
        await session.execute(delete(model).where(model.user_id == user_id))
