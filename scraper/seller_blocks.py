"""Verkäufer sperren: Artikel gesperrter Verkäufer werden nicht mehr gemeldet.

Zwei Arten (Tabelle ``blocked_sellers``):
  * für ALLE   (owner_discord_id = "")   - nur Admins; gilt für jeden Filter
  * persönlich (owner_discord_id = Nutzer) - jeder für seine eigenen Filter (/filter_neu),
    also seinen eigenen Treffer-Kanal bzw. seine Privatnachrichten

Der Poller fragt pro Suche einmal ``snapshot()`` ab (Speicher, alle 60 s oder nach einer
Änderung neu aus der DB) und prüft dann ohne Datenbank je Artikel ``blocked(...)``.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field

from sqlalchemy import delete, select

from database.models import BlockedSeller, Listing
from database.session import session_scope

logger = logging.getLogger("scraper.seller_blocks")

GLOBAL = ""
RELOAD_SECONDS = 60.0
_MEMBER_RE = re.compile(r"/member/(\d+)")


@dataclass(frozen=True)
class BlockSnapshot:
    by_owner: dict[str, frozenset[str]] = field(default_factory=dict)

    def blocked(self, seller_id: str | None, owner_discord_id: str | None = "") -> bool:
        """True = Artikel dieses Verkäufers NICHT melden (für alle gesperrt oder vom Filter-Besitzer)."""
        if not seller_id:
            return False
        sid = str(seller_id)
        if sid in self.by_owner.get(GLOBAL, ()):
            return True
        owner = str(owner_discord_id or "")
        return bool(owner) and sid in self.by_owner.get(owner, ())


_cache: BlockSnapshot | None = None
_loaded_at = 0.0


def invalidate() -> None:
    global _cache
    _cache = None


async def snapshot() -> BlockSnapshot:
    global _cache, _loaded_at
    if _cache is not None and time.monotonic() - _loaded_at < RELOAD_SECONDS:
        return _cache
    try:
        async with session_scope() as db:
            rows = (await db.execute(select(BlockedSeller.seller_id, BlockedSeller.owner_discord_id))).all()
    except Exception:  # Sperrliste darf die Suche nie aufhalten - dann eben mit der alten/leeren Liste
        logger.exception("Sperrliste der Verkäufer konnte nicht geladen werden")
        _loaded_at = time.monotonic()
        _cache = _cache or BlockSnapshot()
        return _cache
    groups: dict[str, set[str]] = {}
    for seller_id, owner in rows:
        groups.setdefault(owner or GLOBAL, set()).add(str(seller_id))
    _cache = BlockSnapshot({k: frozenset(v) for k, v in groups.items()})
    _loaded_at = time.monotonic()
    return _cache


async def resolve_seller(text: str) -> tuple[str, str] | None:
    """Profil-Link, Nummer oder Verkäufername -> (seller_id, login). None = unbekannt.
    Namen kennt der Bot nur von Verkäufern, deren Artikel er schon gesehen hat."""
    text = (text or "").strip().lstrip("@")
    if not text:
        return None
    match = _MEMBER_RE.search(text)
    seller_id = match.group(1) if match else (text if text.isdigit() else None)
    async with session_scope() as db:
        if seller_id:
            login = (await db.execute(
                select(Listing.seller_login).where(Listing.seller_id == seller_id, Listing.seller_login.is_not(None))
                .order_by(Listing.id.desc()).limit(1))).scalar_one_or_none()
            if not login and match:  # Link wie /member/123-name -> Name aus dem Link
                rest = text[match.end():].lstrip("-").split("?")[0].split("/")[0]
                login = rest
            return seller_id, login or ""
        row = (await db.execute(
            select(Listing.seller_id, Listing.seller_login)
            .where(Listing.seller_login.ilike(text), Listing.seller_id.is_not(None))
            .order_by(Listing.id.desc()).limit(1))).first()
    return (str(row[0]), row[1] or text) if row else None


async def block(seller_id: str, seller_login: str, owner_discord_id: str, created_by: str) -> bool:
    """Sperrt den Verkäufer. False = war schon gesperrt."""
    owner = str(owner_discord_id or GLOBAL)
    async with session_scope() as db:
        exists = (await db.execute(select(BlockedSeller.id).where(
            BlockedSeller.seller_id == str(seller_id), BlockedSeller.owner_discord_id == owner))).first()
        if exists:
            return False
        db.add(BlockedSeller(seller_id=str(seller_id), seller_login=seller_login or "",
                             owner_discord_id=owner, created_by=str(created_by)))
    invalidate()
    return True


async def unblock(seller_id: str, owner_discord_id: str) -> bool:
    owner = str(owner_discord_id or GLOBAL)
    async with session_scope() as db:
        result = await db.execute(delete(BlockedSeller).where(
            BlockedSeller.seller_id == str(seller_id), BlockedSeller.owner_discord_id == owner))
        removed = bool(result.rowcount)
    invalidate()
    return removed


async def list_blocks(owner_discord_id: str) -> list[BlockedSeller]:
    owner = str(owner_discord_id or GLOBAL)
    async with session_scope() as db:
        rows = (await db.execute(select(BlockedSeller).where(BlockedSeller.owner_discord_id == owner)
                                 .order_by(BlockedSeller.created_at.desc()))).scalars().all()
        return list(rows)


async def find_block(text: str, owner_discord_id: str) -> BlockedSeller | None:
    """Für /verkaeufer_entsperren: auch Namen aus der eigenen Sperrliste finden (ohne Listing-Tabelle)."""
    owner = str(owner_discord_id or GLOBAL)
    text = (text or "").strip().lstrip("@")
    match = _MEMBER_RE.search(text)
    sid = match.group(1) if match else (text if text.isdigit() else None)
    async with session_scope() as db:
        query = select(BlockedSeller).where(BlockedSeller.owner_discord_id == owner)
        query = query.where(BlockedSeller.seller_id == sid) if sid else query.where(BlockedSeller.seller_login.ilike(text))
        return (await db.execute(query.limit(1))).scalar_one_or_none()
