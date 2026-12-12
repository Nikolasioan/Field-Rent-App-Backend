"""FastAPI application factory."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api.router import api_router
from app.core.config import Environment, get_settings
from app.core.database import engine
from app.core.errors import register_exception_handlers
from app.core.integrity import set_app_attest_verifier
from app.core.middleware import BodySizeLimitMiddleware, RequestContextMiddleware, SecurityHeadersMiddleware
from app.modules.bookings.jobs import run_periodically
from app.modules.integrity.service import AppAttestAssertionVerifier
from app.modules.leagues.share import router as league_share_router


def create_app() -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        job = None
        if settings.environment != Environment.TEST:
            job = asyncio.create_task(run_periodically())
        yield
        if job is not None:
            job.cancel()
        await engine.dispose()

    docs_enabled = not settings.is_production
    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )

    # Middleware order: the last added runs first.
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.is_production)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_bytes)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    # No CORSMiddleware on purpose: the API serves a native app, not browsers on other origins.

    register_exception_handlers(app)
    set_app_attest_verifier(AppAttestAssertionVerifier())
    app.include_router(api_router, prefix=settings.api_prefix)
    app.include_router(league_share_router)  # short links at the site root: /l/{id}

    media_root = Path(settings.media_root)
    media_root.mkdir(parents=True, exist_ok=True)
    app.mount(settings.media_url_path, StaticFiles(directory=media_root, check_dir=False), name="media")

    @app.get("/health", include_in_schema=False)
    async def health() -> dict[str, str]:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return {"status": "ok"}

    return app


app = create_app()
