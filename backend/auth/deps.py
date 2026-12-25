"""FastAPI dependencies for authentication/authorization.

Auth model: JWT in an httpOnly, Secure, SameSite=Strict cookie (safe from
XSS reading it, unlike localStorage). Because it's cookie-based, it needs
CSRF protection - handled via a double-submit pattern where the CSRF value
is embedded as a JWT claim AND mirrored into a second, JS-readable cookie
that the frontend echoes back as a header on state-changing requests.
"""

from __future__ import annotations

import secrets

from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.security import decode_access_token
from database.models import User
from database.session import get_db


async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
    access_token: str | None = Cookie(default=None),
) -> User:
    if not access_token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    try:
        payload = decode_access_token(access_token)
    except Exception as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired session") from exc

    result = await db.execute(select(User).where(User.username == payload.get("sub")))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User not found or disabled")

    # Stashed for verify_csrf below, so we only decode the JWT once per request.
    request.state.csrf_claim = payload.get("csrf")
    return user


async def require_admin(user: User = Depends(get_current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin privileges required")
    return user


async def verify_csrf(
    request: Request,
    _user: User = Depends(get_current_user),
    x_csrf_token: str | None = Header(default=None),
) -> None:
    """Add as a dependency on every POST/PUT/PATCH/DELETE route."""
    expected = getattr(request.state, "csrf_claim", None)
    if not expected or not x_csrf_token or not secrets.compare_digest(str(expected), x_csrf_token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF token missing or invalid")
