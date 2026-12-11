from datetime import UTC, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.schemas import Page
from app.modules.admin.audit_log.schemas import AuditEntryOut, AuditFilters
from app.modules.admin.models import AdminAuditLog
from app.modules.admin.query import contains_any, count, escape_like, page_of


async def list_entries(session: AsyncSession, filters: AuditFilters) -> Page[AuditEntryOut]:
    stmt = select(AdminAuditLog)
    if filters.q:
        stmt = stmt.where(
            contains_any(
                filters.q,
                AdminAuditLog.admin_email,
                AdminAuditLog.target_label,
                AdminAuditLog.target_id,
                AdminAuditLog.reason,
                AdminAuditLog.ip,
            )
        )
    if filters.admin_id:
        stmt = stmt.where(AdminAuditLog.admin_id == filters.admin_id)
    if filters.action:
        if "." in filters.action:
            stmt = stmt.where(AdminAuditLog.action == filters.action)
        else:
            stmt = stmt.where(AdminAuditLog.action.like(f"{escape_like(filters.action)}.%", escape="\\"))
    if filters.target_type:
        stmt = stmt.where(AdminAuditLog.target_type == filters.target_type)
    if filters.target_id:
        stmt = stmt.where(AdminAuditLog.target_id == filters.target_id)
    if filters.date_from:
        stmt = stmt.where(AdminAuditLog.created_at >= datetime.combine(filters.date_from, time.min, tzinfo=UTC))
    if filters.date_to:
        end = datetime.combine(filters.date_to, time.min, tzinfo=UTC) + timedelta(days=1)
        stmt = stmt.where(AdminAuditLog.created_at < end)
    total = await count(session, stmt)
    rows = (await session.scalars(page_of(stmt.order_by(AdminAuditLog.id.desc()), filters.paging))).all()
    return Page(
        items=[AuditEntryOut.model_validate(r) for r in rows],
        total=total,
        page=filters.page,
        page_size=filters.page_size,
    )
