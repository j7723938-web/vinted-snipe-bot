"""
Sliding session: an ACTIVE user is never logged out.

Before (bug reported 15.11.2026): the login token lasted a fixed 30 minutes and was never renewed, so after 30 minutes
of work every request was "not authenticated" - the dashboard threw the user out and the KI-Agent could not save chats.

Now: every authenticated /api request whose token is older than ``renew_after_seconds`` gets a fresh token + cookies in
the same response (works for streamed answers too: the Set-Cookie header goes out with the response start). The token lives
``access_token_expire_minutes`` (default 14 days) counted from the LAST renewal, i.e. 14 days without any use.
The CSRF value is kept unchanged on renewal, so requests that are already in flight cannot fail with 403.
"""

from __future__ import annotations

import time
from http.cookies import SimpleCookie

import jwt

from backend.auth.security import create_access_token, decode_access_token
from config import get_settings

_NO_RENEW_PATHS = ("/api/auth/login", "/api/auth/logout", "/api/auth/register")


def _cookie_header(name: str, value: str, *, httponly: bool, max_age: int, secure: bool) -> bytes:
    parts = [f"{name}={value}", f"Max-Age={max_age}", "Path=/", "SameSite=strict"]
    if httponly:
        parts.insert(1, "HttpOnly")
    if secure:
        parts.append("Secure")
    return "; ".join(parts).encode("latin-1")


def renewal_cookies(headers: list[tuple[bytes, bytes]], now: float | None = None) -> list[bytes] | None:
    """Set-Cookie header values for a renewed session, or None if no renewal is needed (no/invalid/fresh token)."""
    settings = get_settings()
    raw = next((v for k, v in headers if k.lower() == b"cookie"), b"").decode("latin-1")
    if not raw:
        return None
    jar: SimpleCookie = SimpleCookie()
    try:
        jar.load(raw)
    except Exception:
        return None
    morsel = jar.get("access_token")
    if morsel is None:
        return None
    try:
        payload = decode_access_token(morsel.value)
    except jwt.PyJWTError:
        return None
    if payload.get("type") != "access" or not payload.get("sub") or not payload.get("csrf"):
        return None
    lifetime = settings.access_token_expire_minutes * 60
    remaining = float(payload["exp"]) - (now if now is not None else time.time())
    if remaining <= 0 or lifetime - remaining < settings.session_renew_after_seconds:
        return None
    token = create_access_token(username=payload["sub"], csrf=payload["csrf"])        # same CSRF value on purpose
    return [
        _cookie_header("access_token", token, httponly=True, max_age=lifetime, secure=settings.cookie_secure),
        _cookie_header("csrf_token", str(payload["csrf"]), httponly=False, max_age=lifetime, secure=settings.cookie_secure),
    ]


CURRENT_PATH = ""


class SessionRenewMiddleware:
    """Pure ASGI middleware (does not buffer streamed responses)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        global CURRENT_PATH
        if scope["type"] == "http":
            CURRENT_PATH = scope.get("path", "")   # nur für den Blockier-Detektiv (scraper/poller.py)
        if scope["type"] != "http" or not scope.get("path", "").startswith("/api/") or scope["path"] in _NO_RENEW_PATHS:
            await self.app(scope, receive, send)
            return
        renewed = renewal_cookies(list(scope.get("headers") or []))
        if not renewed:
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start" and message.get("status", 500) < 400:
                headers = list(message.get("headers") or [])
                already = any(k.lower() == b"set-cookie" and v.startswith(b"access_token=") for k, v in headers)
                if not already:
                    headers += [(b"set-cookie", c) for c in renewed]
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)
