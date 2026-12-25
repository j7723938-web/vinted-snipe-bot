"""
Community mode: every Discord user has their OWN bot settings, filters and
(via /setup) their own Vinted account. Used by the slash commands in bot/client.py
and by scraper/account_watch.py (personal message/sale notifications).

Personal settings (table discord_user_settings, JSON):
  messages  - DM for new Vinted chat messages on the user's linked account (default off)
  sold      - DM when something on the user's linked account was sold   (default off)
  paused_filters - filter ids paused by /einstellungen "Filter-Treffer an/aus" (resumed with "an")
  private_channel_id, private_guild_id - own hidden hit channel (bot/private_channels.py)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select

from config.runtime import get_override
from database.models import DiscordUserSettings, SearchFilter, User
from database.session import session_scope

logger = logging.getLogger("bot.community")

DEFAULT_MAX_FILTERS = 5          # per Discord user (dashboard setting "community_max_filters")
USER_DEFAULTS: dict[str, Any] = {"messages": False, "sold": False, "paused_filters": [],
                                 "private_channel_id": "", "private_guild_id": ""}

# Orders with these words in their status did not really happen (money back / cancelled).
_VOID_WORDS = ("storn", "erstatt", "fehlgeschlagen", "abgebrochen", "cancel", "refund", "fail", "rückerstatt")


# --------------------------------------------------------------------------
# personal settings
# --------------------------------------------------------------------------

def normalize_user_settings(raw: Any) -> dict:
    out = {k: (list(v) if isinstance(v, list) else v) for k, v in USER_DEFAULTS.items()}
    if isinstance(raw, dict):
        for key in ("messages", "sold"):
            if key in raw:
                out[key] = bool(raw[key])
        for key in ("private_channel_id", "private_guild_id"):
            value = str(raw.get(key) or "").strip()
            out[key] = value if value.isdigit() else ""
        ids = raw.get("paused_filters")
        if isinstance(ids, list):
            out["paused_filters"] = [int(i) for i in ids if str(i).isdigit()][:100]
    return out


async def get_user_settings(discord_user_id: str | int) -> dict:
    async with session_scope() as db:
        row = await db.get(DiscordUserSettings, str(discord_user_id))
        return normalize_user_settings(row.data if row else {})


async def update_user_settings(discord_user_id: str | int, discord_name: str = "", **changes: Any) -> dict:
    key = str(discord_user_id)
    async with session_scope() as db:
        row = await db.get(DiscordUserSettings, key)
        if row is None:
            row = DiscordUserSettings(discord_user_id=key, discord_name=(discord_name or "")[:100], data={})
            db.add(row)
        data = normalize_user_settings(row.data)
        data.update(changes)
        data = normalize_user_settings(data)
        row.data = data                         # new dict -> SQLAlchemy sees the change
        if discord_name:
            row.discord_name = discord_name[:100]
        return data


async def users_with_notifications() -> list[tuple[str, dict]]:
    """[(discord_user_id, settings)] of everyone who wants message or sale DMs."""
    async with session_scope() as db:
        rows = (await db.execute(select(DiscordUserSettings))).scalars().all()
        out = []
        for r in rows:
            s = normalize_user_settings(r.data)
            if s["messages"] or s["sold"]:
                out.append((r.discord_user_id, s))
        return out


# --------------------------------------------------------------------------
# own filters
# --------------------------------------------------------------------------

async def max_filters() -> int:
    raw = (await get_override("community_max_filters")) or ""
    try:
        return max(0, min(50, int(raw)))
    except ValueError:
        return DEFAULT_MAX_FILTERS


async def _dashboard_owner_id(db) -> int:
    """Discord filters belong to the first admin of the dashboard (so they also show up there)."""
    uid = (await db.execute(select(User.id).order_by(User.is_admin.desc(), User.id).limit(1))).scalar_one_or_none()
    if uid is None:
        raise RuntimeError("Im Dashboard gibt es noch keinen Benutzer")
    return uid


async def own_filters(discord_user_id: str | int) -> list[SearchFilter]:
    async with session_scope() as db:
        rows = (await db.execute(select(SearchFilter).where(SearchFilter.discord_owner_id == str(discord_user_id))
                                 .order_by(SearchFilter.id))).scalars().all()
        return list(rows)


async def filter_number(discord_user_id: str | int, filter_id: int) -> int:
    """Number of the filter for THIS user (1, 2, 3 ... in creation order) - the database id is global and
    confused people (user wish 24.11.: "#8" for someone's first filter). Shifts up when an older one is deleted."""
    ids = [f.id for f in await own_filters(discord_user_id)]
    return ids.index(filter_id) + 1 if filter_id in ids else 0


async def create_own_filter(discord_user_id: str | int, *, name: str, source_url: str, channel_id: str,
                            price_max: float | None, unlimited: bool = False) -> SearchFilter:
    from filters.vinted_url import country_from_url, normalize_vinted_url

    url = normalize_vinted_url(source_url)          # ValueError with a German message if it's no search link
    if not url:
        raise ValueError("Bitte einen Link einer Vinted-Suche einfügen.")
    key = str(discord_user_id)
    async with session_scope() as db:
        if not unlimited:
            count = (await db.execute(select(func.count()).select_from(SearchFilter)
                                      .where(SearchFilter.discord_owner_id == key))).scalar_one()
            limit = await max_filters()
            if count >= limit:
                raise ValueError(f"Du hast schon {count} Filter (höchstens {limit}). Lösche erst einen (/filter_liste).")
        sf = SearchFilter(
            owner_id=await _dashboard_owner_id(db), name=(name or "Mein Filter")[:128], source_url=url,
            country=country_from_url(url) or "de", discord_channel_id=str(channel_id), discord_owner_id=key,
            price_max=price_max, is_active=True,
        )
        db.add(sf)
        await db.flush()
        await db.refresh(sf)
        return sf


async def get_own_filter(discord_user_id: str | int, filter_id: int) -> SearchFilter | None:
    async with session_scope() as db:
        sf = await db.get(SearchFilter, filter_id)
        return sf if sf is not None and sf.discord_owner_id == str(discord_user_id) else None


async def edit_filter(filter_id: int, *, name: str | None = None, price_max: float | None = None,
                      source_url: str | None = None) -> list[str]:
    """Changes name / max price (0 = none) / search link. Returns what changed (German, for the answer)."""
    from filters.vinted_url import country_from_url, normalize_vinted_url

    changes: list[str] = []
    url = None
    if source_url:
        url = normalize_vinted_url(source_url)
        if not url:
            raise ValueError("Bitte einen Link einer Vinted-Suche einfügen.")
    async with session_scope() as db:
        sf = await db.get(SearchFilter, filter_id)
        if sf is None:
            raise ValueError("Filter nicht gefunden")
        if name:
            sf.name = name[:128]
            changes.append(f"Name „{sf.name}“")
        if price_max is not None:
            sf.price_max = price_max or None
            changes.append(f"bis {price_max:.0f} €" if price_max else "keine Preisgrenze")
        if url:
            sf.source_url = url
            sf.country = country_from_url(url) or sf.country
            changes.append("neuer Such-Link")
    return changes


async def set_filter_active(filter_id: int, active: bool) -> None:
    async with session_scope() as db:
        sf = await db.get(SearchFilter, filter_id)
        if sf is not None:
            sf.is_active = active


async def delete_filter(filter_id: int) -> None:
    async with session_scope() as db:
        sf = await db.get(SearchFilter, filter_id)
        if sf is not None:
            await db.delete(sf)


# --------------------------------------------------------------------------
# profit (/gewinn)
# --------------------------------------------------------------------------

def _parse_date(value: Any) -> datetime | None:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            d = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return None


def _amount(order: dict) -> float | None:
    p = order.get("price")
    if isinstance(p, dict) and p.get("amount") is not None:
        try:
            return float(p["amount"])
        except (TypeError, ValueError):
            return None
    return None


def is_void(order: dict) -> bool:
    status = str(order.get("status") or "").lower()
    return any(w in status for w in _VOID_WORDS)


def period_starts(now: datetime) -> dict[str, tuple[datetime, datetime]]:
    """{key: (start, end)} for this month, last month and this year (end exclusive)."""
    month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last = (month.replace(year=month.year - 1, month=12) if month.month == 1 else month.replace(month=month.month - 1))
    nxt = (month.replace(year=month.year + 1, month=1) if month.month == 12 else month.replace(month=month.month + 1))
    year = month.replace(month=1)
    return {
        "month": (month, nxt),
        "last_month": (last, month),
        "year": (year, year.replace(year=year.year + 1)),
    }


@dataclass
class PeriodResult:
    label: str
    sold_sum: float = 0.0
    sold_n: int = 0
    bought_sum: float = 0.0
    bought_n: int = 0
    skipped: int = 0               # cancelled/refunded or without price
    currencies: set = field(default_factory=set)

    @property
    def profit(self) -> float:
        return self.sold_sum - self.bought_sum


def summarize_profit(sold: list[dict], bought: list[dict], now: datetime) -> list[PeriodResult]:
    labels = {"month": f"Dieser Monat ({now:%m/%Y})", "last_month": "Letzter Monat", "year": f"Dieses Jahr ({now:%Y})"}
    periods = period_starts(now)
    results = {k: PeriodResult(labels[k]) for k in periods}
    for kind, orders in (("sold", sold), ("bought", bought)):
        for o in orders:
            d = _parse_date(o.get("date"))
            if d is None:
                continue
            amount = _amount(o)
            for key, (start, end) in periods.items():
                if not (start <= d < end):
                    continue
                r = results[key]
                if amount is None or is_void(o):
                    r.skipped += 1
                    continue
                cur = (o.get("price") or {}).get("currency") or "EUR"
                r.currencies.add(cur)
                if kind == "sold":
                    r.sold_sum += amount
                    r.sold_n += 1
                else:
                    r.bought_sum += amount
                    r.bought_n += 1
    return [results["month"], results["last_month"], results["year"]]


async def collect_orders(view, account_id: int, kind: str, since: datetime, max_pages: int = 15) -> list[dict]:
    """All orders of one kind back to `since` (Vinted lists newest first)."""
    out: list[dict] = []
    for page in range(1, max_pages + 1):
        res = await view.orders(account_id, kind, page)
        orders = res.get("orders") or []
        out += orders
        dates = [d for d in (_parse_date(o.get("date")) for o in orders) if d is not None]
        if not res.get("has_more") or not orders or (dates and min(dates) < since):
            break
    return out


def money(value: float) -> str:
    return f"{value:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")
