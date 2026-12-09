"""Public Terms of Service and Privacy Policy pages, linked from the app's sign-up and sign-in pages
(and usable as the policy URLs in the Google and Facebook developer consoles)."""

from typing import Annotated

from fastapi import APIRouter, Header, Query
from fastapi.responses import HTMLResponse

from app.core.config import get_settings
from app.modules.auth.service import pick_locale
from app.modules.legal.documents import DOCUMENTS, DocumentKind
from app.modules.legal.render import render_document

router = APIRouter(prefix="/legal", tags=["legal"])

# The page only needs its own inline stylesheet: no scripts, images, fonts or frames.
_HEADERS = {
    "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    "cache-control": "public, max-age=3600",
}


@router.get("/{kind}", response_class=HTMLResponse)
async def legal_document(
    kind: DocumentKind,
    lang: Annotated[str | None, Query(pattern="^(en|el)$")] = None,
    accept_language: Annotated[str | None, Header()] = None,
) -> HTMLResponse:
    locale = lang or pick_locale(accept_language)
    version = get_settings().legal_version
    html = render_document(DOCUMENTS[(kind, locale)], lang=locale, version=version)
    return HTMLResponse(html, headers=_HEADERS)
