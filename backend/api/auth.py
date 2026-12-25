from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.deps import get_current_user, require_admin, verify_csrf
from backend.auth.security import create_access_token, generate_csrf_token, hash_password, verify_password
from backend.auth.login_guard import guard
from backend.core.rate_limit import client_ip, limiter
from backend.schemas import LoginRequest, UserCreate, UserRead
from config import get_settings
from database.models import User
from database.session import get_db

router = APIRouter(prefix="/api/auth", tags=["auth"])
settings = get_settings()


def _set_auth_cookies(response: Response, *, username: str) -> None:
    csrf = generate_csrf_token()
    token = create_access_token(username=username, csrf=csrf)
    secure = settings.cookie_secure
    response.set_cookie(
        "access_token", token, httponly=True, secure=secure, samesite="strict",
        max_age=settings.access_token_expire_minutes * 60,
    )
    # Deliberately NOT httponly - the frontend must be able to read this and
    # echo it back as X-CSRF-Token on mutating requests (double-submit CSRF).
    response.set_cookie(
        "csrf_token", csrf, httponly=False, secure=secure, samesite="strict",
        max_age=settings.access_token_expire_minutes * 60,
    )


@router.post("/login", response_model=UserRead)
@limiter.limit(settings.rate_limit_login)
async def login(
    request: Request, credentials: LoginRequest, response: Response, db: AsyncSession = Depends(get_db)
) -> User:
    ip = client_ip(request)
    blocked = guard.check(ip, credentials.username)
    if blocked:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, blocked)
    result = await db.execute(select(User).where(User.username == credentials.username))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active or not verify_password(credentials.password, user.hashed_password):
        guard.failed(ip, credentials.username)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Falscher Benutzername oder falsches Passwort")
    guard.success(ip)

    user.last_login_at = datetime.utcnow()
    await db.flush()
    _set_auth_cookies(response, username=user.username)
    return user


@router.post("/logout", dependencies=[Depends(verify_csrf)])
async def logout(response: Response, _user: User = Depends(get_current_user)) -> dict:
    response.delete_cookie("access_token")
    response.delete_cookie("csrf_token")
    return {"ok": True}


@router.get("/me", response_model=UserRead)
async def me(user: User = Depends(get_current_user)) -> User:
    return user


@router.get("/admin-check", status_code=status.HTTP_204_NO_CONTENT)
async def admin_check(_user: User = Depends(require_admin)) -> Response:
    """Für nginx `auth_request` : 204 = angemeldeter Admin, sonst 401/403."""
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
async def register(payload: UserCreate, db: AsyncSession = Depends(get_db)) -> User:
    """Open (no auth needed) ONLY until the very first user exists - that
    first call bootstraps the initial admin account. Every call after that
    requires an authenticated admin, enforced below."""
    count = (await db.execute(select(func.count()).select_from(User))).scalar_one()

    if count > 0:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Registrierung ist geschlossen - weitere Benutzer über /api/auth/users (Admin) anlegen.",
        )

    user = User(
        username=payload.username,
        hashed_password=hash_password(payload.password),
        is_admin=True,  # the bootstrap user is always an admin
    )
    db.add(user)
    await db.flush()
    return user


@router.get("/users", response_model=list[UserRead])
async def list_users(db: AsyncSession = Depends(get_db), _admin: User = Depends(require_admin)) -> list[User]:
    result = await db.execute(select(User).order_by(User.id))
    return list(result.scalars().all())


@router.post("/users", response_model=UserRead, status_code=status.HTTP_201_CREATED, dependencies=[Depends(verify_csrf)])
async def create_user(
    payload: UserCreate, db: AsyncSession = Depends(get_db), _admin: User = Depends(require_admin)
) -> User:
    existing = await db.execute(select(User.id).where(User.username == payload.username))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Benutzername bereits vergeben")
    user = User(username=payload.username, hashed_password=hash_password(payload.password), is_admin=payload.is_admin)
    db.add(user)
    await db.flush()
    return user


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(verify_csrf)])
async def delete_user(
    user_id: int, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)
) -> None:
    if user_id == admin.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Du kannst dich nicht selbst löschen")
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Benutzer nicht gefunden")
    await db.delete(user)
