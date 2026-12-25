from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.deps import get_current_user
from backend.auth.security import decode_access_token
from backend.core.logging_config import broadcaster
from backend.schemas import LogEntryRead
from database.models import LogEntry, LogLevel, User
from database.session import AsyncSessionLocal, get_db

router = APIRouter(prefix="/api", tags=["logs"])
logger = logging.getLogger("backend.api.logs")


@router.get("/logs", response_model=list[LogEntryRead])
async def get_logs(
    level: LogLevel | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
    before_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> list[LogEntry]:
    stmt = select(LogEntry).order_by(desc(LogEntry.id)).limit(limit)
    if level is not None:
        stmt = stmt.where(LogEntry.level == level)
    if before_id is not None:
        stmt = stmt.where(LogEntry.id < before_id)
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def _authenticate_websocket(websocket: WebSocket) -> bool:
    """WebSockets don't carry our normal cookie-based dependency automatically
    across all browsers/proxies consistently, so we accept the same
    httpOnly cookie the browser already attaches during the handshake and
    validate it manually."""
    token = websocket.cookies.get("access_token")
    if not token:
        return False
    try:
        payload = decode_access_token(token)
    except Exception:
        return False

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User.id).where(User.username == payload.get("sub")))
        return result.scalar_one_or_none() is not None


@router.websocket("/ws/logs")
async def ws_logs(websocket: WebSocket) -> None:
    if not await _authenticate_websocket(websocket):
        await websocket.close(code=4401)
        return

    await websocket.accept()
    queue = broadcaster.subscribe()
    try:
        while True:
            payload = await queue.get()
            await websocket.send_json(payload)
    except WebSocketDisconnect:
        pass
    finally:
        broadcaster.unsubscribe(queue)
