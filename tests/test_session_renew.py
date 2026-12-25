"""Gleitende Sitzung: aktive Nutzer fliegen nicht mehr nach 30 Minuten raus."""

import time
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from backend.auth.security import create_access_token, decode_access_token
from backend.auth.session import SessionRenewMiddleware, renewal_cookies
from config import get_settings

S = get_settings()
LIFETIME = S.access_token_expire_minutes * 60


def token(age_seconds=0, csrf="CSRF123", sub="admin", typ="access", secret=None, lifetime=LIFETIME):
    """A token that was issued ``age_seconds`` ago."""
    exp = datetime.now(timezone.utc) + timedelta(seconds=lifetime - age_seconds)
    return jwt.encode({"sub": sub, "csrf": csrf, "exp": exp, "type": typ}, secret or S.jwt_secret, algorithm=S.jwt_algorithm)


def hdr(tok, extra=""):
    return [(b"host", b"x"), (b"cookie", f"access_token={tok}; csrf_token=CSRF123{extra}".encode())]


def test_session_lasts_14_days_by_default():
    assert S.access_token_expire_minutes == 14 * 24 * 60


def test_fresh_token_is_not_renewed():
    assert renewal_cookies(hdr(token(age_seconds=60))) is None


def test_token_older_than_an_hour_is_renewed_with_the_same_csrf():
    cookies = renewal_cookies(hdr(token(age_seconds=4000)))
    assert cookies and len(cookies) == 2
    access = cookies[0].decode()
    assert access.startswith("access_token=") and "HttpOnly" in access and f"Max-Age={LIFETIME}" in access and "SameSite=strict" in access
    new_payload = decode_access_token(access.split(";")[0].split("=", 1)[1])
    assert new_payload["csrf"] == "CSRF123" and new_payload["sub"] == "admin"            # CSRF unchanged: requests in flight keep working
    assert float(new_payload["exp"]) - time.time() > LIFETIME - 60
    csrf_cookie = cookies[1].decode()
    assert csrf_cookie.startswith("csrf_token=CSRF123") and "HttpOnly" not in csrf_cookie  # JS must still be able to read it


def test_old_30_minute_tokens_from_before_the_fix_are_upgraded_at_once():
    assert renewal_cookies(hdr(token(age_seconds=600, lifetime=1800))) is not None


@pytest.mark.parametrize("tok", ["", "kaputt", "a.b.c"])
def test_garbage_is_never_renewed(tok):
    assert renewal_cookies(hdr(tok)) is None


def test_expired_token_is_never_renewed():
    assert renewal_cookies(hdr(token(age_seconds=LIFETIME + 10))) is None


def test_forged_signature_is_never_renewed():
    assert renewal_cookies(hdr(token(age_seconds=5000, secret="falscher-schluessel-der-lang-genug-ist-1234567890"))) is None


def test_wrong_token_type_or_missing_claims_are_not_renewed():
    assert renewal_cookies(hdr(token(age_seconds=5000, typ="refresh"))) is None
    assert renewal_cookies(hdr(token(age_seconds=5000, csrf=""))) is None


def test_no_cookie_header_means_no_renewal():
    assert renewal_cookies([(b"host", b"x")]) is None


# --- the ASGI wrapper ----------------------------------------------------------------------------------------

async def call(mw, path, tok, status=200, existing_cookie=False, scope_type="http"):
    sent = []

    async def app(scope, receive, send):
        h = [(b"content-type", b"application/json")]
        if existing_cookie:
            h.append((b"set-cookie", b"access_token=; Max-Age=0"))
        await send({"type": "http.response.start", "status": status, "headers": h})
        await send({"type": "http.response.body", "body": b"{}"})

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(m):
        sent.append(m)

    await SessionRenewMiddleware(app)({"type": scope_type, "path": path, "headers": hdr(tok)}, receive, send)
    return sent


async def test_middleware_adds_cookies_to_a_normal_api_response():
    sent = await call(None, "/api/ki-agent/chats", token(age_seconds=5000))
    cookies = [v for k, v in sent[0]["headers"] if k == b"set-cookie"]
    assert len(cookies) == 2 and sent[1]["body"] == b"{}"


async def test_middleware_leaves_fresh_sessions_and_non_api_paths_alone():
    assert not [1 for k, _ in (await call(None, "/api/x", token(60)))[0]["headers"] if k == b"set-cookie"]
    assert not [1 for k, _ in (await call(None, "/assets/app.js", token(5000)))[0]["headers"] if k == b"set-cookie"]


async def test_middleware_does_not_touch_login_logout_or_errors():
    for path in ("/api/auth/login", "/api/auth/logout"):
        assert not [1 for k, _ in (await call(None, path, token(5000)))[0]["headers"] if k == b"set-cookie"]
    assert not [1 for k, _ in (await call(None, "/api/x", token(5000), status=401))[0]["headers"] if k == b"set-cookie"]


async def test_middleware_does_not_override_a_cookie_the_endpoint_sets():
    cookies = [v for k, v in (await call(None, "/api/x", token(5000), existing_cookie=True))[0]["headers"] if k == b"set-cookie"]
    assert cookies == [b"access_token=; Max-Age=0"]


async def test_websockets_are_passed_through_untouched():
    sent = []

    async def app(scope, receive, send):
        sent.append(scope["type"])

    await SessionRenewMiddleware(app)({"type": "websocket", "path": "/api/ws/logs", "headers": hdr(token(5000))}, None, None)
    assert sent == ["websocket"]
