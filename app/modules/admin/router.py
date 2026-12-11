"""Every admin route, under {API_PREFIX}/admin, behind the admin gate (switch and IP allowlist)."""

from fastapi import APIRouter, Depends

from app.modules.admin.account.router import router as account_router
from app.modules.admin.audit_log.router import router as audit_router
from app.modules.admin.auth.router import router as auth_router
from app.modules.admin.bookings.router import router as bookings_router
from app.modules.admin.dashboard.router import router as dashboard_router
from app.modules.admin.deps import admin_gate
from app.modules.admin.growth.router import router as growth_router
from app.modules.admin.leagues.router import router as leagues_router
from app.modules.admin.reviews.router import router as reviews_router
from app.modules.admin.team.router import router as team_router
from app.modules.admin.users.router import router as users_router
from app.modules.admin.venues.router import router as venues_router

admin_router = APIRouter(prefix="/admin", dependencies=[Depends(admin_gate)])

for router in (
    auth_router,
    account_router,
    dashboard_router,
    growth_router,
    users_router,
    venues_router,
    bookings_router,
    reviews_router,
    leagues_router,
    audit_router,
    team_router,
):
    admin_router.include_router(router)
