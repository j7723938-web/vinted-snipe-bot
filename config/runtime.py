"""
Deployment-time config lives in `.env` (config/settings.py). A handful of
values are explicitly meant to be changeable from the dashboard *without* a
restart - currently just the poll interval, since that's the one people
actually tweak often. Everything else editable in the "Settings" page is
still persisted (so it round-trips in the UI and survives restarts) but
some of it (bot token re-auth, semaphore size for max concurrent searches)
genuinely needs a process restart to take effect - documented in
docs/INSTALLATION.md rather than silently pretending otherwise.

A short TTL cache avoids hitting the DB on every single poll tick.
"""

from __future__ import annotations

import time

from config import get_settings
from database.models import AppSetting
from database.session import session_scope

_CACHE_TTL_SECONDS = 5.0
_cache: dict[str, tuple[float, str]] = {}


async def get_override(key: str) -> str | None:
    cached = _cache.get(key)
    if cached and (time.monotonic() - cached[0]) < _CACHE_TTL_SECONDS:
        return cached[1]

    async with session_scope() as db:
        row = await db.get(AppSetting, key)
        value = row.value if row else None

    if value is not None:
        _cache[key] = (time.monotonic(), value)
    return value


async def set_override(key: str, value: str, *, is_secret: bool = False) -> None:
    async with session_scope() as db:
        row = await db.get(AppSetting, key)
        if row is None:
            db.add(AppSetting(key=key, value=value, is_secret=is_secret))
        else:
            row.value = value
            row.is_secret = is_secret
    _cache[key] = (time.monotonic(), value)


async def get_poll_interval_seconds() -> int:
    override = await get_override("poll_interval_seconds")
    return int(override) if override else get_settings().poll_interval_seconds
