"""The admin session cookie.

HttpOnly (scripts can't read it), SameSite=Strict (never sent on requests started by other sites),
and over HTTPS Secure with the __Host- prefix (only this exact host, path /, can't be set by a
sibling subdomain). No Max-Age: it ends with the browser, and the server ends it sooner (idle and
absolute limits).
"""

from fastapi import Request, Response

from app.core.config import get_settings


def cookie_name() -> str:
    return "__Host-sportspot_admin" if get_settings().admin_cookie_secure else "sportspot_admin"


def read_session_token(request: Request) -> str | None:
    token = request.cookies.get(cookie_name())
    if not token or len(token) > 100:
        return None
    return token


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        cookie_name(),
        token,
        httponly=True,
        secure=get_settings().admin_cookie_secure,
        samesite="strict",
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        cookie_name(), path="/", secure=get_settings().admin_cookie_secure, httponly=True, samesite="strict"
    )
