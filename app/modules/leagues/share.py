"""Shareable league links.

`/l/{league_id}` is the link the app shares for a public league. With the app installed, Android
opens it straight in the app (verified App Link, see `/.well-known/assetlinks.json`), and so does iOS
(Universal Link, see `/.well-known/apple-app-site-association`). Otherwise the browser shows a small
page with the league's name and a button that opens the app, or the store when the app isn't there.
Private leagues have no public page: they answer exactly like an unknown id, so a link can't reveal
that a private league exists.
"""

import html
import uuid
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import func, select

from app.api.deps import SessionDep
from app.core.config import get_settings
from app.core.rate_limit import RateLimit
from app.modules.leagues.models import League, Team

router = APIRouter(include_in_schema=False)

_HEADERS = {
    # Inline styles only: no scripts, images, fonts or frames.
    "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    "cache-control": "public, max-age=300",
    "referrer-policy": "no-referrer",
    "vary": "User-Agent",  # the "Open in the app" link differs between iOS and Android
}

_SPORTS = {
    "football": "Football",
    "basketball": "Basketball",
    "tennis": "Tennis",
    "padel": "Padel",
    "volleyball": "Volleyball",
}

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<meta name="robots" content="noindex">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{subtitle}">
<meta property="og:site_name" content="SportSpot">
<style>
body{{margin:0;font-family:system-ui,-apple-system,Roboto,sans-serif;background:#f4f6f5;color:#1b1f1d;
display:flex;min-height:100vh;align-items:center;justify-content:center}}
main{{background:#fff;border-radius:20px;padding:32px 28px;max-width:360px;width:calc(100% - 40px);
text-align:center;box-shadow:0 2px 16px rgba(0,0,0,.06)}}
h1{{font-size:22px;margin:8px 0 4px}}p{{color:#5b635f;margin:0 0 24px}}
a.btn{{display:block;padding:14px;border-radius:999px;background:#1f7a4d;color:#fff;text-decoration:none;
font-weight:600;margin-bottom:12px}}a.alt{{color:#1f7a4d;text-decoration:none;font-weight:600}}
.brand{{font-weight:700;color:#1f7a4d;letter-spacing:.3px}}
</style></head>
<body><main>
<div class="brand">SportSpot</div>
<h1>{title}</h1>
<p>{subtitle}</p>
{actions}
</main></body></html>"""


def share_url(league_id: uuid.UUID) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/l/{league_id}"


def _store_url() -> str:
    return f"https://play.google.com/store/apps/details?id={get_settings().android_package_name}"


def _store_links() -> str:
    links = [f'<a class="alt" href="{html.escape(_store_url())}">Get SportSpot on Google Play</a>']
    app_store = get_settings().ios_app_store_url
    if app_store:
        links.append(f'<a class="alt" href="{html.escape(app_store)}">Download on the App Store</a>')
    return "<br>".join(links)


def _is_ios(request: Request) -> bool:
    agent = request.headers.get("user-agent", "")
    return any(device in agent for device in ("iPhone", "iPad", "iPod"))


def _app_url(league_id: uuid.UUID, *, ios: bool = False) -> str:
    """An Android intent link (opens the app on the league, or Google Play when it isn't installed),
    or on iOS the app's own URL scheme (Universal Links already open the app when it is installed)."""
    if ios:
        return f"sportspot://leagues/{league_id}"
    package = get_settings().android_package_name
    fallback = quote(_store_url(), safe="")
    return (
        f"intent://leagues/{league_id}#Intent;scheme=sportspot;package={package};S.browser_fallback_url={fallback};end"
    )


def _page(title: str, subtitle: str, actions: str, status_code: int = 200) -> HTMLResponse:
    body = _PAGE.format(title=html.escape(title), subtitle=html.escape(subtitle), actions=actions)
    return HTMLResponse(body, status_code=status_code, headers=_HEADERS)


@router.get(
    "/l/{league_id}",
    response_class=HTMLResponse,
    dependencies=[Depends(RateLimit("league_share_page", limit=300, window_seconds=3600))],
)
async def league_page(league_id: uuid.UUID, request: Request, session: SessionDep) -> HTMLResponse:
    league = await session.scalar(select(League).where(League.id == league_id, League.is_public.is_(True)))
    store = _store_links()
    if league is None:
        return _page("League not found", "This league doesn't exist or isn't public.", store, status_code=404)
    teams = await session.scalar(select(func.count()).where(Team.league_id == league.id)) or 0
    parts = [_SPORTS.get(league.sport.value, league.sport.value.title())]
    if league.season:
        parts.append(league.season)
    parts.append(f"{teams} team" if teams == 1 else f"{teams} teams")
    actions = (
        f'<a class="btn" href="{html.escape(_app_url(league.id, ios=_is_ios(request)))}">Open in the app</a>{store}'
    )
    return _page(league.name, " · ".join(parts), actions)


@router.get("/.well-known/assetlinks.json")
async def asset_links() -> JSONResponse:
    """Lets Android verify that the app may open this site's /l/ links directly."""
    settings = get_settings()
    statements: list[dict[str, Any]] = []
    if settings.android_app_link_fingerprints:
        statements.append(
            {
                "relation": ["delegate_permission/common.handle_all_urls"],
                "target": {
                    "namespace": "android_app",
                    "package_name": settings.android_package_name,
                    "sha256_cert_fingerprints": settings.android_app_link_fingerprints,
                },
            }
        )
    return JSONResponse(statements, headers={"cache-control": "public, max-age=3600"})


@router.get("/.well-known/apple-app-site-association")
async def apple_app_site_association() -> JSONResponse:
    """Lets iOS open this site's /l/ links directly in the app (Universal Links). Apple's CDN fetches
    it over HTTPS, without redirects, as JSON."""
    app_id = get_settings().ios_app_id
    details = [{"appIDs": [app_id], "components": [{"/": "/l/*"}]}] if app_id else []
    return JSONResponse({"applinks": {"details": details}}, headers={"cache-control": "public, max-age=3600"})
