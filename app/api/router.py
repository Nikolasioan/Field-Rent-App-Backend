"""Aggregates every module router under the versioned API prefix."""

from fastapi import APIRouter

from app.modules.admin.router import admin_router
from app.modules.auth.router import account_router
from app.modules.auth.router import router as auth_router
from app.modules.availability.router import owner_router as availability_owner_router
from app.modules.availability.router import public_router as availability_router
from app.modules.bookings.router import owner_router as bookings_owner_router
from app.modules.bookings.router import router as bookings_router
from app.modules.companies.router import owner_router as companies_owner_router
from app.modules.companies.router import public_router as companies_router
from app.modules.favorites.router import router as favorites_router
from app.modules.fields.router import owner_router as fields_owner_router
from app.modules.fields.router import public_router as fields_router
from app.modules.insights.router import owner_router as insights_owner_router
from app.modules.leagues.router import (
    invites_router,
    join_requests_router,
    leagues_router,
    matches_router,
    players_router,
    teams_router,
)
from app.modules.legal.router import router as legal_router
from app.modules.notifications.router import router as notifications_router
from app.modules.payments.router import owner_router as payments_owner_router
from app.modules.payments.router import router as payments_router
from app.modules.promotions.router import owner_router as promotions_owner_router
from app.modules.promotions.router import router as promotions_router
from app.modules.reviews.router import owner_router as reviews_owner_router
from app.modules.reviews.router import router as reviews_router
from app.modules.users.router import router as users_router

api_router = APIRouter()

# Player / public API
for router in (
    auth_router,
    favorites_router,  # before users_router: /me/favorites must not be shadowed
    notifications_router,
    users_router,
    account_router,
    companies_router,
    fields_router,
    availability_router,
    promotions_router,  # before bookings_router: POST /bookings/quote
    bookings_router,
    reviews_router,
    payments_router,
    leagues_router,
    join_requests_router,
    invites_router,
    teams_router,
    players_router,
    matches_router,
    legal_router,
):
    api_router.include_router(router)

# Company (owner) API – every route requires an owner account *and* ownership of the resource
for router in (
    companies_owner_router,
    fields_owner_router,
    availability_owner_router,
    bookings_owner_router,
    insights_owner_router,
    promotions_owner_router,
    reviews_owner_router,
    payments_owner_router,
):
    api_router.include_router(router)

# Admin console API: its own accounts and cookie sessions; app tokens never work here.
api_router.include_router(admin_router)
