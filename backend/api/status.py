from __future__ import annotations

import time
from pathlib import Path

import psutil
from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.deps import get_current_user, require_admin, verify_csrf
from backend.schemas import StatusResponse
from database.models import Listing, Notification, SearchFilter, User
from database.session import get_db

router = APIRouter(prefix="/api/status", tags=["status"])

_RPI_THERMAL_PATH = Path("/sys/class/thermal/thermal_zone0/temp")
_backend_started_at = time.monotonic()


def _read_rpi_temperature() -> float | None:
    try:
        raw = _RPI_THERMAL_PATH.read_text().strip()
        return round(int(raw) / 1000, 1)
    except (FileNotFoundError, ValueError, PermissionError):
        return None


@router.get("", response_model=StatusResponse)
async def get_status(
    request: Request, db: AsyncSession = Depends(get_db), _user: User = Depends(get_current_user)
) -> StatusResponse:
    bot = getattr(request.app.state, "bot_manager", None)
    poller = getattr(request.app.state, "poller", None)
    mem = psutil.virtual_memory()

    listings_total = (await db.execute(select(func.count()).select_from(Listing))).scalar_one()
    notifications_sent = (
        await db.execute(select(func.count()).select_from(Notification).where(Notification.status == "sent"))
    ).scalar_one()
    active_filters = (
        await db.execute(select(func.count()).select_from(SearchFilter).where(SearchFilter.is_active.is_(True)))
    ).scalar_one()

    return StatusResponse(
        bot_online=bool(bot and bot.is_online),
        bot_uptime_seconds=bot.uptime_seconds if bot else 0.0,
        backend_uptime_seconds=time.monotonic() - _backend_started_at,
        cpu_percent=psutil.cpu_percent(interval=0.1),
        ram_percent=mem.percent,
        ram_used_mb=round(mem.used / 1024 / 1024, 1),
        ram_total_mb=round(mem.total / 1024 / 1024, 1),
        temperature_celsius=_read_rpi_temperature(),
        listings_found_total=listings_total,
        notifications_sent_total=notifications_sent,
        active_filter_count=active_filters,
        active_poll_tasks=poller.active_task_count if poller else 0,
    )


# -- Sperr-Ruhe (scraper/block_guard.py) -------------------------------------------------------

@router.get("/vinted-block")
async def vinted_block(_user: User = Depends(get_current_user)) -> dict:
    """Läuft gerade eine Sperr-Ruhe (Vinted-Sperre)? Für die Anzeige im Dashboard."""
    from scraper.block_guard import get_guard
    return get_guard().status()


@router.post("/vinted-block/resume")
async def vinted_block_resume(_admin: User = Depends(require_admin), _csrf: None = Depends(verify_csrf)) -> dict:
    """Knopf „Jetzt testen“: Ruhe sofort beenden - die nächste Anfrage an Vinted ist der Test."""
    from scraper.block_guard import get_guard
    guard = get_guard()
    guard.resume_now()
    return guard.status()
