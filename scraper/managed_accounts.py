"""
Vinted Account Manager: any number of the user's own Vinted accounts, managed
from the dashboard (orders, shipping labels, own items, uploading items).

Isolation ("like a private window per account"): every account has its OWN
session state - access/refresh token, anon_id and cookies - stored encrypted per
account (table managed_vinted_accounts). Requests go through a cookie-jar-less
aiohttp session and send only that account's cookies, so nothing is shared
between accounts or with the anonymous scraper. No fingerprint/IP tricks.

Login works like /setup in Discord: the user copies the `refresh_token_web`
cookie from a private browser window (Vinted's login itself has a captcha that
is deliberately not automated). Tokens rotate on every refresh, the keepalive
loop keeps the sessions alive.

Vinted endpoints (checked 14.11.2026 without login: 401 = exists):
  GET  /users/current                     own profile
  GET  /my_orders?type=sold|purchased     orders
  GET  /transactions/<id>                 order details (shipment)
  GET  /shipments/<id>/label_url          shipping label (PDF link)
  GET  /shipments/<id>/label_options      label options
  POST /photos                            photo upload (multipart)
  POST /item_upload/items | /item_upload/drafts   new item / draft
  GET  /item_upload/catalogs, /item_upload/brands, /item_upload/colors   (public)
  GET  /size_groups?catalog_ids=<id>      sizes for a category (OLD numbers, women's sizes changed 11/2026)
  POST /item_upload/attributes            fields + sizes of the upload form for a category (no side effects)
The answers are not documented. Fields are read defensively, and the STRUCTURE
of every new answer (keys only, never values) is saved to
/app/data/account_manager_structure.json so the parsing can be adjusted.
"""

from __future__ import annotations

import asyncio
import json
import re
import logging
import time
import uuid
from typing import Any

import aiohttp

from scraper.account import AccountStore, VintedAccount, VintedApiError, VintedAuthError
from scraper.vinted_client import USER_AGENT

logger = logging.getLogger("scraper.managed_accounts")

STRUCTURE_FILE = "/app/data/account_manager_structure.json"
REUPLOAD_DIR = "/app/data/reupload_backup"
# Neu hochladen: so lange nach dem Löschen warten, bevor die Fotos neu hochgeladen werden.
# Lädt man die Fotos hoch, während der alte Artikel noch online ist (früherer Ablauf),
# erkennt Vinted sie als Kopie und löscht das neue Inserat als "doppeltes Angebot".
RELIST_WAIT_SECONDS = 30
READ_FILE = "/app/data/account_manager_read.json"   # when YOU last opened a chat in the dashboard
KEEPALIVE_SECONDS = 10 * 60
PUBLIC_CACHE_SECONDS = 24 * 3600

# Vinted's item conditions (status_id) - the same on all Vinted domains.
CONDITIONS = [
    {"id": 6, "title": "Neu mit Etikett"},
    {"id": 1, "title": "Neu ohne Etikett"},
    {"id": 2, "title": "Sehr gut"},
    {"id": 3, "title": "Gut"},
    {"id": 4, "title": "Zufriedenstellend"},
]
# Package sizes (package_size_id). Vinted rejects an unknown id with a message.
PACKAGE_SIZES = [
    {"id": 1, "title": "Klein", "hint": "passt in einen großen Umschlag (z. B. T-Shirt, Kosmetik)"},
    {"id": 2, "title": "Mittel", "hint": "passt in einen Schuhkarton (z. B. Schuhe, Pulli)"},
    {"id": 3, "title": "Groß", "hint": "passt in einen Umzugskarton (z. B. Jacke, Stiefel)"},
]


class ManagedAccountError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _shape(value: Any, depth: int = 0) -> Any:
    """Keys/types only - never values (no names, addresses, tokens)."""
    if depth > 6:
        return "…"
    if isinstance(value, dict):
        return {k: _shape(v, depth + 1) for k, v in list(value.items())[:60]}
    if isinstance(value, list):
        return [_shape(value[0], depth + 1)] if value else []
    return type(value).__name__


def _record_structure(name: str, payload: Any) -> None:
    try:
        try:
            with open(STRUCTURE_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
        shape = _shape(payload)
        if data.get(name) != shape:
            data[name] = shape
            with open(STRUCTURE_FILE, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
    except Exception:  # never break a request because of this
        logger.debug("Struktur nicht gespeichert", exc_info=True)


def _first_list(payload: Any, *keys: str) -> list:
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    for k in keys:
        if isinstance(payload.get(k), list):
            return payload[k]
    for v in payload.values():
        if isinstance(v, list) and v and isinstance(v[0], dict):
            return v
    return []


def _price(value: Any) -> dict | None:
    """{amount, currency} from Vinted's many price formats."""
    if value is None:
        return None
    if isinstance(value, dict):
        amount = value.get("amount", value.get("value"))
        cur = value.get("currency_code") or value.get("currency") or "EUR"
        try:
            return {"amount": float(amount), "currency": cur}
        except (TypeError, ValueError):
            return None
    try:
        return {"amount": float(str(value).replace(",", ".")), "currency": "EUR"}
    except ValueError:
        return None


def _photo_url(obj: Any) -> str | None:
    if not isinstance(obj, dict):
        return None
    for key in ("photo", "main_photo", "item_photo"):
        if isinstance(obj.get(key), dict):
            url = _photo_url(obj[key])
            if url:
                return url
    if isinstance(obj.get("photos"), list) and obj["photos"]:
        return _photo_url(obj["photos"][0])
    thumbs = obj.get("thumbnails")
    if isinstance(thumbs, list):
        for t in thumbs:
            if isinstance(t, dict) and t.get("type") in ("thumb310x430", "thumb364x428", "thumb310", "thumb150x210"):
                return t.get("url")
    for key in ("url", "full_size_url", "image_url"):
        val = obj.get(key)
        if isinstance(val, str) and val.startswith("http") and any(x in val for x in (".jpg", ".jpeg", ".png", ".webp", "images")):
            return val
    return None


def _message_photos(entity: Any) -> list[str]:
    """Fotos einer Chat-Nachricht (entity.photos, 05.12.2026): Liste der Bild-Adressen, größte
    sinnvolle Größe zuerst (full_size_url, sonst url, sonst Vorschaubild)."""
    out: list[str] = []
    photos = entity.get("photos") if isinstance(entity, dict) else None
    for ph in photos if isinstance(photos, list) else []:
        url = None
        if isinstance(ph, str) and ph.startswith("http"):
            url = ph
        elif isinstance(ph, dict):
            for key in ("full_size_url", "url"):
                val = ph.get(key)
                if isinstance(val, str) and val.startswith("http"):
                    url = val
                    break
            if not url:
                url = _photo_url(ph)
                if not url:
                    for t in ph.get("thumbnails") or []:
                        if isinstance(t, dict) and isinstance(t.get("url"), str) and t["url"].startswith("http"):
                            url = t["url"]
        if url and url not in out:
            out.append(url)
    return out[:20]


def _find(obj: Any, key: str, depth: int = 0) -> Any:
    """First value of `key` anywhere in a nested answer."""
    if depth > 6:
        return None
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _find(v, key, depth + 1)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj[:50]:
            r = _find(v, key, depth + 1)
            if r is not None:
                return r
    return None


def _user_brief(obj: Any) -> dict | None:
    if not isinstance(obj, dict):
        return None
    login = obj.get("login") or obj.get("username") or obj.get("name")
    if not login and not obj.get("id"):
        return None
    return {"id": obj.get("id"), "login": login, "photo": _photo_url(obj)}


def _ts(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(value))
    return str(value)


def _epoch(value: Any) -> float | None:
    """Seconds since 1970 from a Vinted time (number or ISO text), None if unknown."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        from datetime import datetime, timezone
        try:
            d = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    return None


def _vinted_message(exc: VintedApiError) -> str:
    """Readable error incl. Vinted's field errors (e.g. upload validation)."""
    payload = exc.payload if isinstance(exc.payload, dict) else {}
    parts = []
    if payload.get("message"):
        parts.append(str(payload["message"]))
    errors = payload.get("errors")
    if isinstance(errors, list):
        for e in errors[:8]:
            if isinstance(e, dict):
                parts.append(f"{e.get('field', '')}: {e.get('value') or e.get('message') or ''}".strip(": "))
    elif isinstance(errors, dict):
        for k, v in list(errors.items())[:8]:
            parts.append(f"{k}: {v}")
    if payload.get("quiet"):            # Sperr-Ruhe (scraper/block_guard.py): Text nennt die Uhrzeit
        return str(exc)
    if exc.status == 403:
        return "Vinteds Bot-Schutz (Captcha) blockiert gerade Anfragen vom Server. Bitte später nochmal oder direkt auf Vinted bzw. in der App."
    return " · ".join(p for p in parts if p) or str(exc)


# ---------------------------------------------------------------------------
# storage
# ---------------------------------------------------------------------------

class ManagedAccountStore(AccountStore):
    """Encrypted session of one managed account (row in managed_vinted_accounts)."""

    def __init__(self, account_id: int) -> None:
        super().__init__(discord_user_id="")
        self.account_id = account_id

    async def load(self) -> dict | None:
        from backend.auth.security import decrypt_secret
        from database.models import ManagedVintedAccount
        from database.session import session_scope

        async with session_scope() as db:
            row = await db.get(ManagedVintedAccount, self.account_id)
            stored = row.state_enc if row else ""
        return json.loads(decrypt_secret(stored)) if stored else None

    async def save(self, data: dict | None) -> None:
        from backend.auth.security import encrypt_secret
        from database.models import ManagedVintedAccount
        from database.session import session_scope

        async with session_scope() as db:
            row = await db.get(ManagedVintedAccount, self.account_id)
            if row is None:
                return
            row.state_enc = encrypt_secret(json.dumps(data)) if data else ""


# ---------------------------------------------------------------------------
# manager
# ---------------------------------------------------------------------------

def _item_attributes(form: dict) -> list[dict]:
    """Attributes for a new item: the ones read from the old item, plus condition/size from the form
    (newer Vinted versions expect these as item_attributes in addition to status_id/size_id)."""
    attrs = [dict(a) for a in form.get("item_attributes") or [] if isinstance(a, dict) and a.get("code")]
    codes = {a["code"] for a in attrs}
    if "condition" not in codes and form.get("status_id"):
        attrs.append({"code": "condition", "ids": [int(form["status_id"])]})
    if "size" not in codes and form.get("size_id"):
        attrs.append({"code": "size", "ids": [int(form["size_id"])]})
    return attrs


def _size_groups_from_attributes(payload: Any) -> list[dict] | None:
    """Größen-Gruppen aus POST /item_upload/attributes. [] = Kategorie hat keine Größe, None = unbekannte Antwort."""
    attrs = payload.get("attributes") if isinstance(payload, dict) else None
    if not isinstance(attrs, list):
        return None
    size = next((a for a in attrs if isinstance(a, dict) and a.get("code") == "size"), None)
    if size is None:
        return []
    conf = size.get("configuration") if isinstance(size.get("configuration"), dict) else {}
    groups: list[dict] = []
    loose: list[dict] = []

    def leaves(opts: list, out: list) -> None:
        for o in opts or []:
            if not isinstance(o, dict):
                continue
            if o.get("options"):
                leaves(o["options"], out)
            elif o.get("id") is not None and o.get("type") != "group":
                out.append({"id": int(o["id"]), "title": o.get("title") or str(o["id"])})

    for o in conf.get("options") or []:
        if not isinstance(o, dict):
            continue
        if o.get("type") == "group" or o.get("options"):
            sizes: list[dict] = []
            leaves(o.get("options") or [], sizes)
            if sizes:
                groups.append({"id": o.get("id"), "title": o.get("title") or o.get("group_title") or "", "sizes": sizes})
        else:
            leaves([o], loose)
    if loose:
        groups.insert(0, {"id": 0, "title": conf.get("title") or "Größe", "sizes": loose})
    return groups


def _size_key(title: str) -> str:
    return " ".join(str(title or "").lower().replace("\u2013", "-").split())


def _map_legacy_sizes(old_groups: list[dict], new_groups: list[dict]) -> dict[int, int]:
    """Alte Größen-Nummern -> neue über den Namen: „S / 36 / 8“ -> „S“ (bzw. „EU 36“), „Einheitsgröße“ -> gleich."""
    new_by_title: dict[str, int] = {}
    for g in new_groups:
        for s in g["sizes"]:
            new_by_title.setdefault(_size_key(s["title"]), s["id"])
    valid = {s["id"] for g in new_groups for s in g["sizes"]}
    out: dict[int, int] = {}
    for g in old_groups:
        for s in g.get("sizes") or []:
            sid, title = s.get("id"), _size_key(s.get("title"))
            if sid is None or sid in valid:
                continue
            parts = [p.strip() for p in title.split("/") if p.strip()]
            cands = [title] + parts[:1] + ([f"eu {parts[1]}"] if len(parts) > 1 else [])
            for c in cands:
                if c in new_by_title:
                    out[int(sid)] = new_by_title[c]
                    break
    return out


# Nachrichten-Arten (live gemessen 03.12.2026, Gateway-Chat): "message" = von einer Person geschrieben;
# "status_message" (Gekauft!, Versendet, Geliefert ...) und "action_message" (Bewerten, ...) schreibt Vinted.
_PERSON_MESSAGE_TYPES = {"", "message", "text", "reply", "legacy_reply"}


def _message_kind(entity_type: str) -> str:
    return "message" if str(entity_type or "").strip().lower() in _PERSON_MESSAGE_TYPES else "status"


_PRICE_ONLY = re.compile(r"^\s*\d[\d.\s]*(?:,\d{1,2})?\s*(?:€|eur)\s*$", re.I)


def _inbox_is_offer(last: dict, text: str) -> bool:
    """Inbox-Liste (Gateway): message_type ist immer "legacy_last_message"; ein Angebot erkennt man am
    reinen Preis ("10,00 €") bzw. am Wort "Angebot" ("… hat dein Angebot angenommen")."""
    if "offer" in str(last.get("message_type", "")).lower():
        return True
    return bool(text) and (bool(_PRICE_ONLY.match(text)) or "angebot" in text.lower())


def _inbox_status_text(c: dict) -> str:
    """Kurztext von Vinted zur Bestellung, z. B. "Verkauft · Packen & verschicken" (statuses/nudges)."""
    parts = []
    for key, field in (("statuses", "status_text"), ("nudges", "nudge_text")):
        for x in c.get(key) or []:
            if isinstance(x, dict) and x.get(field):
                parts.append(str(x[field]))
                break
    return " · ".join(parts)[:120]


class AccountManager:
    def __init__(self, session: aiohttp.ClientSession, csrf_token: str = "") -> None:
        self._session = session
        self._csrf = csrf_token
        self._accounts: dict[int, VintedAccount] = {}
        self._lock = asyncio.Lock()
        self._public_cache: dict[str, tuple[float, Any]] = {}
        self._public_needs_login = False  # Vinted verlangt seit 30.11. Anmeldung für Katalog-Daten
        self._legacy_ids: dict[str, int] = {}     # conversation uuid -> old numeric id (core_id_deprecated)
        self._reuploading: set[tuple[int, int]] = set()   # (account, item) currently being re-uploaded
        self._size_cache: dict[tuple[int, int], tuple[float, list[dict]]] = {}   # (konto, kategorie) -> Größen
        # Discord-Nutzer (/relist): Schlüssel "d<discord-id>" -> sein /setup-Konto (scraper/account.py)
        self._external: dict[str, VintedAccount] = {}
        self.last_suspicious = 0
        self.local_ai = None   # optional: KI, die beim Relist die Beschreibung umformuliert (ohne = Umstellung ohne KI)
        self._read: dict[str, float] | None = None          # "account:chat" -> time you opened it in the dashboard

    # -- "read by me" (green dot) ---------------------------------------------------
    # Opening a chat through the API does not mark it as read on Vinted, so the dashboard
    # remembers itself when you opened it. A chat counts as unread again once a newer message arrives.

    def _read_map(self) -> dict[str, float]:
        if self._read is None:
            try:
                with open(READ_FILE, encoding="utf-8") as fh:
                    data = json.load(fh)
                self._read = {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}
            except (OSError, ValueError, TypeError):
                self._read = {}
        return self._read

    def _mark_read(self, account_id: int, conversation_id: str) -> None:
        data = self._read_map()
        data[f"{account_id}:{conversation_id}"] = time.time()
        if len(data) > 3000:                                   # keep the file small
            for k in sorted(data, key=data.get)[: len(data) - 3000]:
                data.pop(k, None)
        try:
            tmp = READ_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            import os
            os.replace(tmp, READ_FILE)
        except OSError:
            logger.warning("Gelesen-Status nicht gespeichert")

    def _seen_by_me(self, account_id: int, conversation_id: str, updated: Any) -> bool:
        opened = self._read_map().get(f"{account_id}:{conversation_id}")
        if opened is None:
            return False
        last = _epoch(updated)
        return last is None or last <= opened

    # -- accounts --------------------------------------------------------------

    async def _account(self, account_id: int) -> VintedAccount:
        async with self._lock:
            acc = self._accounts.get(account_id)
            if acc is None:
                acc = VintedAccount(self._session, self._csrf, ManagedAccountStore(account_id))
                await acc.load()
                self._accounts[account_id] = acc
        return acc

    async def _linked(self, account_id: int | str) -> VintedAccount:
        from database.models import ManagedVintedAccount
        from database.session import session_scope

        if isinstance(account_id, str):  # /relist eines Discord-Nutzers mit seinem eigenen Konto
            acc = self._external.get(account_id)
            if acc is None or not acc.is_linked:
                raise VintedAuthError("Kein Vinted-Konto verknüpft - nutze /setup.")
            return acc

        async with session_scope() as db:
            if await db.get(ManagedVintedAccount, account_id) is None:
                raise ManagedAccountError("Konto nicht gefunden")
        acc = await self._account(account_id)
        if not acc.is_linked:
            raise VintedAuthError("Konto ist nicht (mehr) angemeldet - bitte Token neu eintragen.")
        return acc

    async def list(self) -> list[dict]:
        from sqlalchemy import select

        from database.models import ManagedVintedAccount
        from database.session import session_scope

        async with session_scope() as db:
            rows = (await db.execute(select(ManagedVintedAccount).order_by(
                ManagedVintedAccount.sort_order, ManagedVintedAccount.id))).scalars().all()
            items = [(r.id, r.label, r.color, r.created_at) for r in rows]
        out = []
        for rid, label, color, created in items:
            acc = await self._account(rid)
            st = acc.status()
            out.append({
                "id": rid, "label": label, "color": color, "created_at": created.isoformat() if created else None,
                "linked": st.get("linked", False), "login": st.get("login"), "user_id": st.get("user_id"),
                "domain": st.get("domain", "vinted.de"), "last_error": st.get("last_error"),
                "last_refresh_at": st.get("last_refresh_at"),
            })
        return out

    async def add(self, *, label: str, color: str, refresh_token: str, access_token: str = "",
                  domain: str = "vinted.de") -> dict:
        from sqlalchemy import func, select

        from database.models import ManagedVintedAccount
        from database.session import session_scope

        async with session_scope() as db:
            max_sort = (await db.execute(select(func.max(ManagedVintedAccount.sort_order)))).scalar() or 0
            row = ManagedVintedAccount(label=label[:60], color=color[:16] or "#14a085", sort_order=max_sort + 1)
            db.add(row)
            await db.flush()
            new_id = row.id
        try:
            acc = await self._account(new_id)
            await acc.link(refresh_token=refresh_token, access_token=access_token, domain=domain)
        except Exception:
            await self.remove(new_id)
            raise
        await self._check_duplicate(new_id)
        return {"id": new_id}

    async def _check_duplicate(self, account_id: int) -> None:
        acc = await self._account(account_id)
        uid = acc.status().get("user_id")
        for other in await self.list():
            if other["id"] != account_id and uid and other.get("user_id") == uid:
                await self.remove(account_id)
                raise ManagedAccountError(f"Dieses Vinted-Konto ({other.get('login')}) ist schon als „{other['label']}“ eingetragen.")

    async def relink(self, account_id: int, *, refresh_token: str, access_token: str = "", domain: str = "vinted.de") -> None:
        acc = await self._account(account_id)
        await acc.link(refresh_token=refresh_token, access_token=access_token, domain=domain)

    async def update(self, account_id: int, *, label: str | None = None, color: str | None = None) -> None:
        from database.models import ManagedVintedAccount
        from database.session import session_scope

        async with session_scope() as db:
            row = await db.get(ManagedVintedAccount, account_id)
            if row is None:
                raise ManagedAccountError("Konto nicht gefunden")
            if label is not None:
                row.label = label[:60]
            if color is not None:
                row.color = color[:16]

    async def remove(self, account_id: int) -> None:
        from database.models import ManagedVintedAccount
        from database.session import session_scope

        async with self._lock:
            self._accounts.pop(account_id, None)
        async with session_scope() as db:
            row = await db.get(ManagedVintedAccount, account_id)
            if row is not None:
                await db.delete(row)

    async def keepalive_loop(self) -> None:
        """Refresh tokens only live ~7 days - keep every session alive."""
        while True:
            try:
                for item in await self.list():
                    if not item["linked"]:
                        continue
                    acc = await self._account(item["id"])
                    try:
                        await acc.refresh()
                    except Exception as exc:
                        logger.warning("Account Manager: Konto „%s“ nicht erneuert: %s", item["label"], exc)
                    await asyncio.sleep(2)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Account-Manager-Keepalive fehlgeschlagen")
            await asyncio.sleep(KEEPALIVE_SECONDS)

    # -- calls ------------------------------------------------------------------

    async def _call(self, account_id: int, method: str, path: str, *, record: str | None = None, **kw) -> Any:
        acc = await self._linked(account_id)
        try:
            payload = await acc.request(method, path, **kw)
        except VintedApiError as exc:
            raise ManagedAccountError(_vinted_message(exc), exc.status) from exc
        if record:
            _record_structure(record, payload)
        return payload

    async def overview(self, account_id: int) -> dict:
        payload = await self._call(account_id, "GET", "/users/current", record="users_current")
        u = payload.get("user", payload) if isinstance(payload, dict) else {}
        return {
            "id": u.get("id"), "login": u.get("login"), "photo": _photo_url(u),
            "item_count": u.get("item_count"), "followers": u.get("followers_count"),
            "feedback_count": u.get("feedback_count"), "feedback_reputation": u.get("feedback_reputation"),
            "positive_feedback": u.get("positive_feedback_count"), "negative_feedback": u.get("negative_feedback_count"),
            "city": u.get("city"), "country": u.get("country_title") or u.get("country_iso_code"),
            "balance": _price(u.get("balance") or _find(u, "wallet_balance")),
            "profile_url": u.get("profile_url") or (f"https://www.vinted.de/member/{u.get('id')}" if u.get("id") else None),
        }

    # 23.11.2026: www.vinted.de/api/v2/my_orders antwortet plötzlich mit 404 (HTML-Fehlerseite), die Seite
    # /my_orders/sold gibt es auch nicht mehr (nur noch /my_orders). Neue Adresse unbekannt -> der Reihe nach
    # probieren und die funktionierende merken. (gateway, Pfad) - gateway=True = Host api.<domain>.
    # 23.11. abends: echte neue Adresse vom Nutzer (F12-Screenshot), live geprüft für sold + purchased,
    # Antwort hat denselben Aufbau wie früher ({"my_orders": [...], "pagination": {...}}).
    ORDER_ROUTES = (
        (True, "/escrow-orders/api/v2/current-user/escrow-orders?page={page}&per_page=20&type={kind}"),
        (False, "/my_orders?type={kind}&status=all&page={page}&per_page=20"),
        (False, "/my_orders?type={kind}&page={page}&per_page=20"),
        (True, "/api/v2/my_orders?type={kind}&status=all&page={page}&per_page=20"),
        (True, "/my_orders?type={kind}&status=all&page={page}&per_page=20"),
    )

    _orders_route = 0

    async def _orders_payload(self, account_id: int, kind: str, page: int) -> Any:
        start = AccountManager._orders_route
        order = [start] + [i for i in range(len(self.ORDER_ROUTES)) if i != start]
        first_exc: ManagedAccountError | None = None
        for idx in order:
            gateway, path = self.ORDER_ROUTES[idx]
            try:
                payload = await self._call(account_id, "GET", path.format(kind=kind, page=page), gateway=gateway,
                                           record=f"my_orders_{kind}")
            except ManagedAccountError as exc:
                if exc.status not in (404, 405):
                    raise
                first_exc = first_exc or exc
                continue
            if not isinstance(payload, dict) or "raw" in payload:
                continue
            if idx != start:
                logger.info("Bestellungen: neue Vinted-Adresse funktioniert (%s%s)", "api." if gateway else "www./api/v2",
                            path.split("?")[0])
            AccountManager._orders_route = idx      # für alle Konten (auch /setup-Konten der Community)
            return payload
        raise first_exc or ManagedAccountError("Bestellungen: keine Vinted-Adresse antwortet", 404)

    async def orders(self, account_id: int, kind: str, page: int = 1) -> dict:
        kind = "sold" if kind == "sold" else "purchased"
        payload = await self._orders_payload(account_id, kind, page)
        out = []
        for o in _first_list(payload, "my_orders", "orders", "transactions"):
            if not isinstance(o, dict):
                continue
            other = None
            for key in ("buyer", "seller", "opposite_user", "user", "other_user"):
                other = _user_brief(o.get(key))
                if other:
                    break
            status = o.get("status") if isinstance(o.get("status"), str) else None
            user_status = str(o.get("transaction_user_status") or "")
            out.append({
                "transaction_id": o.get("transaction_id") or o.get("id"),
                "conversation_id": o.get("conversation_id") or _find(o, "conversation_id"),
                "title": o.get("title") or _find(o, "title") or "Bestellung",
                "price": _price(o.get("price") or o.get("total_price") or o.get("item_price")),
                "status": _status_text(o.get("status_title") or o.get("transaction_user_status") or status or ""),
                "date": _ts(o.get("date") or o.get("created_at") or o.get("updated_at") or o.get("created_at_ts")),
                "photo": _photo_url(o) or (o.get("photo_url") if isinstance(o.get("photo_url"), str) else None),
                "other_user": other,
                "item_count": o.get("item_count"),
                "stage": _order_stage(user_status, status or ""),
            })
        pagination = payload.get("pagination") if isinstance(payload, dict) else None
        total_pages = (pagination or {}).get("total_pages")
        return {"orders": out, "page": page, "has_more": bool(total_pages and page < total_pages) or (total_pages is None and len(out) >= 20)}

    async def transaction(self, account_id: int, transaction_id: int) -> dict:
        payload = await self._call(account_id, "GET", f"/transactions/{transaction_id}", record="transaction")
        t = payload.get("transaction", payload) if isinstance(payload, dict) else {}
        shipment = t.get("shipment") if isinstance(t.get("shipment"), dict) else (_find(t, "shipment") or {})
        if not isinstance(shipment, dict):
            shipment = {}
        items = []
        for it in _first_list(t.get("order") or t, "items") or ([t["item"]] if isinstance(t.get("item"), dict) else []):
            if isinstance(it, dict):
                items.append({"id": it.get("id"), "title": it.get("title"), "photo": _photo_url(it),
                              "price": _price(it.get("price"))})
        side = t.get("current_user_side") or t.get("user_side")
        offer = t.get("offer")
        return {
            "id": t.get("id") or transaction_id,
            "status": _status_text(t.get("status_title") or (t.get("status") if isinstance(t.get("status"), str) else "") or ""),
            # 18.12.2026: Vinted nennt die Felder jetzt user_side / user_msg_thread_id / total_amount_without_tax
            # (alte Namen waren immer leer -> Portal zeigte bei Einkäufen einen selbst als „Käufer“, „Gesamt“ fehlte).
            "is_seller": (side == "seller") if side else None,
            "buyer": _user_brief(t.get("buyer")), "seller": _user_brief(t.get("seller")),
            "conversation_id": t.get("conversation_id") or t.get("user_msg_thread_id") or _find(t, "conversation_id"),
            "total": _price(t.get("total_amount") or t.get("total_amount_without_tax") or t.get("offer_price")
                            or (offer.get("price") if isinstance(offer, dict) else None) or _find(t, "total_amount")),
            "items": items,
            "photo": next((i["photo"] for i in items if i.get("photo")), None),
            "shipment": {
                "id": shipment.get("id"),
                "status": _status_text(shipment.get("status_title")) or _status_text(t.get("status_title")) or None,
                "carrier": _find(shipment, "carrier_name") or _find(shipment, "carrier"),
                "tracking_code": shipment.get("tracking_code"),
                "tracking_url": shipment.get("tracking_url") or _find(shipment, "tracking_url"),
                "label_url": shipment.get("label_url"),
                "status_code": shipment.get("status") if isinstance(shipment.get("status"), int) else None,
            } if shipment else None,
        }

    async def shipping_label(self, account_id: int, shipment_id: int) -> dict:
        """Label link if Vinted has generated one, else the available options."""
        try:
            payload = await self._call(account_id, "GET", f"/shipments/{shipment_id}/label_url", record="label_url")
            url = _find(payload, "label_url") or _find(payload, "url")
            if url:
                return {"label_url": url}
        except ManagedAccountError as exc:
            first_error = str(exc)
        else:
            first_error = "Noch kein Versandschein vorhanden."
        options: Any = None
        try:
            options = await self._call(account_id, "GET", f"/shipments/{shipment_id}/label_options", record="label_options")
        except ManagedAccountError:
            pass
        return {"label_url": None, "message": first_error, "options": _shape_options(options)}

    async def label_options(self, account_id: int, shipment_id: int) -> dict:
        """Wie Vinted den Versandschein anbietet (Abgabe im Paketshop / Abholung, PDF / QR-Code).
        GET /api/v2/shipments/<id>/label_options (Aufbau bestätigt, account_manager_structure.json)."""
        payload = await self._call(account_id, "GET", f"/shipments/{shipment_id}/label_options", record="label_options")
        return _label_choices(payload)

    async def order_label(self, account_id: int, transaction_id: int, shipment_id: int | None, *,
                          drop_off_type: str | None, label_type: str | None) -> dict:
        """Versandschein bei Vinted ANFORDERN (Status „bestellt“/„bezahlt“ -> Schein wird erstellt).

        Adressen aus Vinteds Web-Code (22.11.2026, Datei der Chat-Seite):
          neu: POST https://api.<domain>/escrow-order-fulfilment/app/v1/escrow_orders/<tx>/shipment/order
          alt: PUT  https://www.<domain>/api/v2/transactions/<tx>/shipment/order (+ seller_address_id)
        Danach erstellt Vinted den Schein im Hintergrund (Sendungs-Status 200 -> 220/230, Fehler = 210).

        25.11.2026 (Fehler „Versandschein konnte nicht erstellt werden“, Nutzer musste ihn in Vinted selbst
        anfordern): Wir schickten IMMER drop_off_type/label_type + pick_up_date=null + reusable=false. Vinteds
        Web-Seite (Code vom 25.11. gelesen) schickt eine Auswahl nur, wenn es wirklich mehrere Möglichkeiten
        gibt - sonst null, und lässt pick_up_date/reusable_package_selected weg. Jetzt genauso
        (``_label_order_body``), vorher Adresse/Telefon wie die Web-Seite prüfen, keine Doppel-Anforderung,
        Status 210 erkennen und dann einmal mit der schlichtesten Anfrage neu versuchen."""
        drop = drop_off_type if drop_off_type in ("point", "home") else None
        ltype = label_type if label_type in ("printable", "digital", "code") else None

        sid, status, title = await self._shipment_state(account_id, transaction_id)
        shipment_id = shipment_id or sid
        if status == LABEL_PROCESSING:
            # Schon angefordert, Vinted erstellt ihn gerade -> NICHT noch einmal bestellen, nur warten.
            logger.info("Account Manager: Versandschein für Bestellung %s wird schon erstellt - nur abholen", transaction_id)
            result = await self._wait_for_label(account_id, transaction_id, shipment_id, ltype)
            return self._label_result(transaction_id, result)
        if status is not None and status >= LABEL_PROCESSED:
            # Schein gibt es schon (oder Sendung ist schon unterwegs) -> nur den Link holen.
            got = await self._ready_label(account_id, transaction_id, shipment_id, ltype)
            if got:
                return {"ordered": True, "label_url": got.get("label_url"), **({"code": got["code"]} if got.get("code") else {})}
            raise ManagedAccountError(f"Für diese Bestellung gibt es schon einen Versandschein ({title or 'Status ' + str(status)}). "
                                      "Bitte im Vinted-Chat öffnen.")

        options: Any = None
        if shipment_id:
            try:
                options = await self._call(account_id, "GET", f"/shipments/{shipment_id}/label_options", record="label_options")
            except ManagedAccountError:
                options = None
        address_id = await self._check_label_requirements(account_id, options)

        body = _label_order_body(options, drop, ltype)
        await self._send_label_order(account_id, transaction_id, body, address_id)
        logger.info("Account Manager: Versandschein angefordert (Konto %s, Bestellung %s, gewählt %s/%s, gesendet %s)",
                    account_id, transaction_id, drop, ltype, body)
        result = await self._wait_for_label(account_id, transaction_id, shipment_id, ltype)

        minimal = _label_order_body(None, None, None)
        if result.get("failed") and body != minimal:
            # Vinted hat den Schein abgelehnt -> einmal so schlicht wie möglich neu anfordern (Vinted wählt selbst).
            logger.warning("Account Manager: Vinted konnte den Versandschein nicht erstellen (Bestellung %s, „%s“) - "
                           "neuer Versuch ohne Auswahl", transaction_id, result.get("status_title"))
            await self._send_label_order(account_id, transaction_id, minimal, address_id)
            result = await self._wait_for_label(account_id, transaction_id, shipment_id, ltype)
        return self._label_result(transaction_id, result)

    def _label_result(self, transaction_id: int, result: dict) -> dict:
        if result.get("failed"):
            logger.warning("Account Manager: Versandschein für Bestellung %s fehlgeschlagen: %s",
                           transaction_id, result.get("status_title"))
            reason = f" (Vinted: „{result['status_title']}“)" if result.get("status_title") else ""
            raise ManagedAccountError(
                f"Vinted konnte den Versandschein nicht erstellen{reason}. Häufige Gründe: Absender-Adresse oder "
                "Telefonnummer fehlt/ungültig, oder der Versanddienst hat gerade eine Störung.")
        if result.get("label_url") or result.get("code"):
            return {"ordered": True, "label_url": result.get("label_url"), **({"code": result["code"]} if result.get("code") else {})}
        return {"ordered": True, "label_url": None,
                "message": "Versandschein ist angefordert - Vinted erstellt ihn noch. In 1-2 Minuten noch einmal auf "
                           "„Versandschein anfordern“ tippen (es wird NICHT doppelt angefordert)."}

    async def _send_label_order(self, account_id: int, transaction_id: int, body: dict, address_id: Any) -> None:
        try:
            await self._call(account_id, "POST", f"/escrow-order-fulfilment/app/v1/escrow_orders/{transaction_id}/shipment/order",
                             gateway=True, json_body=body, record="label_order")
        except ManagedAccountError as exc:
            if exc.status not in (404, 405):
                raise
            # Alter Weg (Web-Seite, wenn ihr Schalter web_create_label_endpoint aus ist): mit Adress-Nummer.
            await self._call(account_id, "PUT", f"/transactions/{transaction_id}/shipment/order",
                             json_body={"seller_address_id": address_id, **body}, record="label_order_v2")

    async def _shipment_state(self, account_id: int, transaction_id: int) -> tuple[int | None, int | None, str]:
        """(Sendungs-Nr., Sendungs-Status, Status-Text) aus GET /transactions/<tx>; bei Fehler (None, None, "")."""
        try:
            payload = await self._call(account_id, "GET", f"/transactions/{transaction_id}", record="transaction")
        except ManagedAccountError:
            return None, None, ""
        t = payload.get("transaction") if isinstance(payload, dict) and isinstance(payload.get("transaction"), dict) else {}
        sh = t.get("shipment") if isinstance(t.get("shipment"), dict) else {}
        sid = sh.get("id") if isinstance(sh.get("id"), int) else None
        status = sh.get("status") if isinstance(sh.get("status"), int) and not isinstance(sh.get("status"), bool) else None
        return sid, status, _status_text(sh.get("status_title")) or ""

    async def _check_label_requirements(self, account_id: int, options: Any) -> Any:
        """Was Vinteds Web-Seite vor dem Anfordern prüft: Telefonnummer (wenn Pflicht) und vollständige
        Absender-Adresse (GET api.<domain>/shipping-estimation/external/shipping_address). Gibt die
        Adress-Nummer zurück (für den alten Weg). Klare Meldung statt einer Anfrage, die sicher scheitert."""
        lo = options.get("label_options") if isinstance(options, dict) and isinstance(options.get("label_options"), dict) else {}
        sender = lo.get("sender") if isinstance(lo.get("sender"), dict) else {}
        if sender.get("phone_number_requirement") == "mandatory" and not sender.get("phone_number"):
            raise ManagedAccountError("Vinted verlangt für diesen Versand deine Telefonnummer. Bitte einmal in der "
                                      "Vinted-App beim Versandschein die Telefonnummer eintragen, danach klappt es hier.")
        try:
            payload = await self._call(account_id, "GET", "/shipping-estimation/external/shipping_address", gateway=True)
        except ManagedAccountError:
            return None
        address = payload.get("address") if isinstance(payload, dict) and isinstance(payload.get("address"), dict) else None
        if address is not None and address.get("is_complete") is False:
            raise ManagedAccountError("Deine Absender-Adresse bei Vinted ist unvollständig. Bitte in Vinted unter "
                                      "Einstellungen → Versand die Adresse ergänzen, danach klappt es hier.")
        return address.get("id") if address else None

    async def _wait_for_label(self, account_id: int, transaction_id: int, shipment_id: int | None,
                              ltype: str | None) -> dict:
        """Wartet bis ~35 s, bis Vinted den Schein fertig hat. Ergebnis: {label_url, code} | {failed, status_title} | {}."""
        for wait in LABEL_WAITS:
            await asyncio.sleep(wait)
            sid, status, title = await self._shipment_state(account_id, transaction_id)
            shipment_id = shipment_id or sid
            if status == LABEL_FAILED:
                return {"failed": True, "status_title": title}
            # Status unbekannt oder Schein fertig (220/230/später) -> Link holen; 200 = wird noch erstellt.
            if status is None or status >= LABEL_PROCESSED:
                got = await self._ready_label(account_id, transaction_id, shipment_id, ltype)
                if got:
                    return got
        return {}

    async def _ready_label(self, account_id: int, transaction_id: int, shipment_id: int | None, ltype: str | None) -> dict | None:
        if shipment_id:
            try:
                payload = await self._call(account_id, "GET", f"/shipments/{shipment_id}/label_url", record="label_url")
                url = _find(payload, "label_url") or _find(payload, "url")
                if url:
                    return {"label_url": url}
            except ManagedAccountError:
                pass
        if ltype in ("digital", "code"):
            try:
                payload = await self._call(account_id, "GET", f"/transactions/{transaction_id}/shipment/digital_label",
                                           record="digital_label")
            except ManagedAccountError:
                return None
            url = _find(payload, "label_url") or _find(payload, "url") or _find(payload, "image_url") or _find(payload, "qr_code_url")
            inner = {k: v for k, v in payload.items() if k != "code"} if isinstance(payload, dict) else payload
            code = next((c for c in (_find(inner, "label_code"), _find(inner, "code"), _find(inner, "pin"))
                         if isinstance(c, str) and c), None)
            if url or code:
                return {"label_url": url, "code": code}
        return None

    async def my_items(self, account_id: int, page: int = 1) -> dict:
        acc = await self._linked(account_id)
        uid = acc.status().get("user_id")
        if not uid:
            await self.overview(account_id)
            uid = acc.status().get("user_id")
        payload = await self._call(account_id, "GET", f"/wardrobe/{uid}/items?page={page}&per_page=40&order=newest_first",
                                   record="wardrobe_items")
        out = []
        for it in _first_list(payload, "items"):
            if not isinstance(it, dict):
                continue
            state = "aktiv"
            if it.get("is_closed") or it.get("item_closing_action") == "sold":
                state = "verkauft"
            elif it.get("is_reserved"):
                state = "reserviert"
            elif it.get("is_hidden"):
                state = "versteckt"
            elif it.get("is_draft"):
                state = "Entwurf"
            out.append({
                "id": it.get("id"), "title": it.get("title"), "price": _price(it.get("price")),
                "photo": _photo_url(it), "state": state, "views": it.get("view_count"),
                "favourites": it.get("favourite_count"), "url": it.get("url"),
                "brand": it.get("brand_title") or it.get("brand"), "size": it.get("size_title") or it.get("size"),
            })
        pagination = payload.get("pagination") if isinstance(payload, dict) else None
        total_pages = (pagination or {}).get("total_pages")
        return {"items": out, "page": page, "has_more": bool(total_pages and page < total_pages)}

    # -- messages ----------------------------------------------------------------------
    # Verified without login (401 = route exists): GET /inbox, GET /conversations/<id>.
    # Sending uses POST /conversations/<id>/replies (as the web app does). Offers are only SHOWN:
    # accept/decline endpoints could not be verified, so the dashboard links to the chat on Vinted.

    async def inbox(self, account_id: int, page: int = 1) -> dict:
        # Since ~11/2026 Vinted's messaging lives on the gateway (conversation ids are UUIDs):
        # GET https://api.<domain>/messaging/main/inbox  (route confirmed 14.11.2026: 403 without login, not 404).
        try:
            payload = await self._call(account_id, "GET", "/messaging/main/inbox", gateway=True, record="inbox_gateway")
        except ManagedAccountError as exc:
            if exc.status in (403, 429):
                # Bot-Schutz/Drosselung: die alte Adresse gibt dann nur eine 404-Seite und verdeckt den
                # eigentlichen Grund (20.12.2026: 80× „HTTP 404 La page n'existe pas“ während der Sperre).
                raise
            payload = await self._call(account_id, "GET", f"/inbox?page={page}&per_page=20", record="inbox")
        out = []
        for c in _first_list(payload, "conversations", "inbox", "items", "data", "results"):
            if not isinstance(c, dict):
                continue
            if "opposite_users" in c or "is_unread_by_current_user" in c:       # new gateway layout
                ou = (c.get("opposite_users") or [{}])[0]
                ud = ou.get("data") if isinstance(ou, dict) and isinstance(ou.get("data"), dict) else {}
                other = {"id": ud.get("id"), "login": ud.get("login_name"), "photo": _photo_url(ud)}
                last = c.get("last_message") if isinstance(c.get("last_message"), dict) else {}
                ld = last.get("data") if isinstance(last.get("data"), dict) else {}
                inv = (c.get("data") or {}).get("inventory_items") if isinstance(c.get("data"), dict) else None
                inv0 = inv[0] if isinstance(inv, list) and inv and isinstance(inv[0], dict) else {}
                photos = inv0.get("photos")
                text = "" if ld.get("is_message_content_hidden") else str(ld.get("content") or "")
                out.append({
                    "id": str(c.get("id") or ""),
                    "unread": bool(c.get("is_unread_by_current_user")),
                    "other_user": other,
                    "last_message": text[:160],
                    "updated": _ts(last.get("created_at") or c.get("created_at")),
                    "title": inv0.get("title"),
                    "photo": _photo_url(photos[0]) if isinstance(photos, list) and photos and isinstance(photos[0], dict) else None,
                    "is_offer": _inbox_is_offer(last, text),
                    # Vinted selbst (Gekauft!, Versendet, Geliefert ...): live 03.12.2026 "is_thread_event": true, Inhalt leer
                    "is_system": bool(ld.get("is_thread_event")),
                    "status_text": _inbox_status_text(c),
                })
                continue
            desc = c.get("description")
            photos = c.get("item_photos")
            out.append({                                                         # old v2 layout
                "id": str(c.get("id") or c.get("conversation_id") or ""),
                "unread": bool(c.get("unread")),
                "other_user": _user_brief(c.get("opposite_user")) or _user_brief(c.get("user")),
                "last_message": (desc if isinstance(desc, str) else "")[:160],
                "updated": _ts(c.get("updated_at") or c.get("updated_at_ts")),
                "title": c.get("item_title") or _find(c, "item_title") or None,
                "photo": _photo_url(photos[0]) if isinstance(photos, list) and photos and isinstance(photos[0], dict) else _photo_url(c),
                "is_offer": "offer" in str(desc or "").lower(),
            })
        for c in out:
            if c["unread"] and self._seen_by_me(account_id, c["id"], c["updated"]):
                c["unread"] = False
        pagination = payload.get("pagination") if isinstance(payload, dict) else None
        total_pages = (pagination or {}).get("total_pages")
        return {"conversations": out, "page": page, "has_more": bool(total_pages and page < total_pages) or (total_pages is None and len(out) >= 20)}

    async def conversation(self, account_id: int, conversation_id: str, *, mark_read: bool = True) -> dict:
        """Both layouts (structure recorded from a real account, 14.11.2026):
        * v2   GET /conversations/<number>             -> {"conversation": {messages:[{id, entity_type, entity, created_at_ts}], transaction:{available_actions,..}}}
        * new  GET api/messaging/main/conversations/<uuid> -> {id, messages:[{id, sender_id, data:{entity_type, entity}}], opposite_users:[{data:{login_name}}], data:{...}}"""
        conversation_id = str(conversation_id)
        acc = await self._account(account_id)
        my_id = acc.status().get("user_id")
        read_by_other: bool | None = None          # did the other person read the chat? (only the old layout says so)
        if "-" in conversation_id:
            payload = await self._call(account_id, "GET", f"/messaging/main/conversations/{conversation_id}",
                                       gateway=True, record="conversation_gateway")
            conv = payload if isinstance(payload, dict) else {}
            raw = []
            for m in conv.get("messages") or []:
                if not isinstance(m, dict):
                    continue
                d = m.get("data") if isinstance(m.get("data"), dict) else {}
                raw.append({"id": m.get("id"), "entity_type": d.get("entity_type") or m.get("message_type"),
                            "entity": d.get("entity") if isinstance(d.get("entity"), dict) else {},
                            "user_id": m.get("sender_id"), "ts": d.get("created_at_ts") or m.get("created_at"),
                            "body": m.get("body") or d.get("body")})
            other = None
            for u in conv.get("opposite_users") or []:
                ud = u.get("data") if isinstance(u, dict) and isinstance(u.get("data"), dict) else {}
                other = {"id": ud.get("id"), "login": ud.get("login_name") or ud.get("login"), "photo": _photo_url(ud)}
                break
            # 18.12.2026: the old /conversations/<n> answers 404 for every chat -> "Gelesen" vanished.
            # The new layout says it as is_seen (seen by the other person; checked live).
            if isinstance(conv.get("is_seen"), bool):
                read_by_other = conv["is_seen"]
            gd = conv.get("data") if isinstance(conv.get("data"), dict) else {}
            items = gd.get("items") if isinstance(gd.get("items"), list) else []
            title = (items[0].get("title") if items and isinstance(items[0], dict) else None)
            photo = _photo_url(items[0]) if items and isinstance(items[0], dict) else None
            price = _price(gd.get("total_price") or gd.get("inquiry_value"))
            actions: list = []
            tx_id = gd.get("transaction_id")
            legacy = conv.get("core_id_deprecated")
            if isinstance(legacy, int):
                self._legacy_ids[conversation_id] = legacy
                try:   # the old layout also lists what Vinted allows for this chat (accept/decline offer, ...)
                    old = await self._call(account_id, "GET", f"/conversations/{legacy}", record="conversation")
                    oconv = old.get("conversation", old) or {}
                    if isinstance(oconv.get("read_by_opposite_user"), bool):
                        read_by_other = oconv["read_by_opposite_user"]
                    otx = oconv.get("transaction") or {}
                    actions = [a for a in (otx.get("available_actions") or []) if isinstance(a, str)]
                    tx_id = otx.get("id") or tx_id
                except ManagedAccountError:
                    pass
            if not actions and tx_id:
                # 16.12.2026: the old /conversations/<n> answers 404 ("Artikel kann nicht mehr gefunden werden")
                # for many chats -> no actions -> no "Angebot senden" button. The transaction itself still lists them.
                try:
                    tpay = await self._call(account_id, "GET", f"/transactions/{int(tx_id)}", record="transaction")
                    ttx = (tpay.get("transaction", tpay) if isinstance(tpay, dict) else None) or {}
                    actions = [a for a in (ttx.get("available_actions") or []) if isinstance(a, str)]
                except (ManagedAccountError, ValueError, TypeError):
                    pass
        else:
            payload = await self._call(account_id, "GET", f"/conversations/{conversation_id}", record="conversation")
            conv = payload.get("conversation", payload) if isinstance(payload, dict) else {}
            raw = []
            for m in conv.get("messages") or []:
                if not isinstance(m, dict):
                    continue
                entity = m.get("entity") if isinstance(m.get("entity"), dict) else {}
                raw.append({"id": m.get("id"), "entity_type": m.get("entity_type"), "entity": entity,
                            "user_id": m.get("user_id") or entity.get("user_id"), "ts": m.get("created_at_ts") or m.get("created_at"),
                            "body": m.get("body")})
            other = _user_brief(conv.get("opposite_user"))
            if isinstance(conv.get("read_by_opposite_user"), bool):
                read_by_other = conv["read_by_opposite_user"]
            tx = conv.get("transaction") if isinstance(conv.get("transaction"), dict) else {}
            title = tx.get("item_title") or _find(conv, "item_title")
            photo = _photo_url(tx.get("item_photo")) if tx.get("item_photo") else None
            price = _price(tx.get("offer_price") or tx.get("item_price"))
            actions = [a for a in (tx.get("available_actions") or []) if isinstance(a, str)]
            tx_id = tx.get("id")
        messages = []
        for m in raw:
            etype = str(m["entity_type"] or "message")
            entity = m["entity"]
            is_offer = "offer" in etype.lower()
            kind = "offer" if is_offer else _message_kind(etype)
            subtitle = None
            if kind == "status":       # von Vinted (Gekauft!, Versendet, Geliefert ...): Titel + Untertitel
                body = entity.get("title") or m["body"] or entity.get("body") or entity.get("notification") or ""
                subtitle = entity.get("subtitle") or None
            else:
                body = m["body"] or entity.get("body") or entity.get("title") or entity.get("subtitle") or ""
            messages.append({
                "id": m["id"],
                "kind": kind,
                "entity_type": etype,
                "mine": bool(kind != "status" and my_id and str(m["user_id"]) == str(my_id)),
                "text": str(body)[:2000],
                "subtitle": str(subtitle)[:1000] if subtitle else None,
                "price": _price(entity.get("price")) if is_offer else None,
                "status": (entity.get("status_title") or entity.get("status")) if is_offer else None,
                "status_code": entity.get("status") if is_offer else None,
                "offer_request_id": entity.get("offer_request_id") if is_offer else None,
                "transaction_id": entity.get("transaction_id") if is_offer else None,
                "current": bool(entity.get("current")) if is_offer else None,
                "time": _ts(m["ts"]) if isinstance(m["ts"], (int, float)) else (m["ts"] or None),
                "photos": _message_photos(entity) if kind != "status" else [],
            })
        # The other person answered after my last text -> they have obviously read it.
        last_text = next((x for x in reversed(messages) if x["kind"] != "status"), None)
        if last_text is not None and not last_text["mine"] and any(x["mine"] for x in messages):
            read_by_other = True
        if mark_read:          # die nächtliche Prüfung liest Chats, ohne den grünen Punkt zu löschen
            self._mark_read(account_id, conversation_id)
        return {
            "id": conversation_id, "other_user": other, "title": title, "photo": photo, "price": price,
            "read_by_other": read_by_other, "messages": messages, "actions": actions, "transaction_id": tx_id, "legacy_id": self._legacy_ids.get(conversation_id),
            "chat_url": f"https://www.{acc.domain}/inbox/{conversation_id}",
        }

    async def upload_message_photo(self, account_id: int, data: bytes, filename: str = "foto.jpg") -> str:
        """Photo for a chat message - exactly like Vinted's web chat (code read 05.12.2026): multipart
        POST /api/v2/photos with photo[type]=user_msg + photo[file] (max. 9 MB), the answer carries the
        temp_uuid that is then sent in the reply as photo_temp_uuids. Returns that temp_uuid."""
        def form() -> aiohttp.FormData:
            f = aiohttp.FormData()
            f.add_field("photo[type]", "user_msg")
            f.add_field("photo[file]", data, filename=filename or "foto.jpg", content_type="image/jpeg")
            return f

        payload = await self._call(account_id, "POST", "/photos", form_factory=form, record="message_photo_upload")
        uuid = None
        if isinstance(payload, dict):
            uuid = payload.get("temp_uuid") or (payload.get("photo") or {}).get("temp_uuid")
        if not uuid:
            raise ManagedAccountError("Vinted hat das Foto nicht angenommen.")
        return str(uuid)

    async def reply(self, account_id: int, conversation_id: str, text: str,
                    photo_temp_uuids: list[str] | None = None) -> dict:
        """Send via the old route POST /conversations/<number>/replies (the number comes with the new chats as
        core_id_deprecated). Only if that is missing the new route of the web chat is used
        (POST api.<domain>/messaging/main/conversations/<uuid>/replies {content, photo_temp_uuids, ...},
        read from Vinted's web code 05.12.2026). Photos: first upload_message_photo(), then pass the temp_uuids."""
        uuids = list(photo_temp_uuids or []) or None
        conversation_id = str(conversation_id)
        legacy = conversation_id if "-" not in conversation_id else self._legacy_ids.get(conversation_id)
        if legacy is None and "-" in conversation_id:
            await self.conversation(account_id, conversation_id)       # fills the mapping
            legacy = self._legacy_ids.get(conversation_id)
        payload = None
        if legacy is not None:
            body = {"reply": {"body": text or None, "photo_temp_uuids": uuids, "is_personalization_message": False}}
            try:
                payload = await self._call(account_id, "POST", f"/conversations/{legacy}/replies", json_body=body,
                                           record="conversation_reply")
            except ManagedAccountError as exc:
                # 16.12.2026: bei manchen (neueren) Artikeln lehnt die alte Adresse ab mit „Artikel kann nicht
                # mehr gefunden werden“, obwohl der Artikel aktiv ist und der Chat offen. Dann über die neue
                # Adresse des Web-Chats senden. Nur bei klarer Ablehnung (4xx) – nicht bei Sperre/Anmeldung.
                if "-" not in conversation_id or exc.status in (401, 429) or not (exc.status and 400 <= exc.status < 500):
                    raise
                logger.info("Antwort über alte Adresse abgelehnt (%s: %s) – sende über messaging/main",
                            exc.status, str(exc)[:80])
        if payload is None:
            body = {"content": text or None, "is_personal_data_sharing_check_skipped": False, "photo_temp_uuids": uuids}
            payload = await self._call(account_id, "POST", f"/messaging/main/conversations/{conversation_id}/replies",
                                       json_body=body, gateway=True, record="conversation_send_gateway")
        return {"ok": True, "id": _find(payload, "id")}

    async def offer_action(self, account_id: int, transaction_id: int, offer_request_id: int, action: str) -> dict:
        """Accept / decline an offer request.
        accept : PUT /api/v2/transactions/<tx>/offer_requests/<id>/accept   (seen in the browser, status 200 - confirmed 14.11.2026)
        decline: PUT .../reject   (also seen in the browser, status 200 - confirmed 14.11.2026)."""
        base = f"/transactions/{int(transaction_id)}/offer_requests/{int(offer_request_id)}"
        names = ["accept"] if action == "accept" else ["reject"]
        last: ManagedAccountError | None = None
        for name in names:
            try:
                payload = await self._call(account_id, "PUT", f"{base}/{name}", json_body={}, record=f"offer_{name}")
                return {"ok": True, "action": name, "status": (payload.get("offer_request") or {}).get("status") if isinstance(payload, dict) else None}
            except ManagedAccountError as exc:
                last = exc
                if exc.status != 404:
                    raise
        raise last or ManagedAccountError("Aktion nicht möglich")

    async def send_offer(self, account_id: int, transaction_id: int, price: float) -> dict:
        """Send an offer on a transaction: POST /api/v2/transactions/<tx>/offers (seen in the browser, status 200).
        The request body was not visible, so the most likely layouts are tried one after the other; Vinted's own
        validation message tells which fields it wants if all of them fail."""
        amount = f"{price:.2f}".rstrip("0").rstrip(".")
        bodies = [{"offer": {"price": amount, "currency": "EUR"}},
                  {"offer": {"price": amount}},
                  {"price": amount, "currency": "EUR"}]
        last: ManagedAccountError | None = None
        for body in bodies:
            try:
                payload = await self._call(account_id, "POST", f"/transactions/{int(transaction_id)}/offers", json_body=body,
                                           record="offer_send")
                return {"ok": True, "layout": list(body.keys())[0], "response_keys": list(payload.keys())[:6] if isinstance(payload, dict) else []}
            except ManagedAccountError as exc:
                last = exc
                if exc.status not in (400, 422):
                    raise
        raise last or ManagedAccountError("Angebot konnte nicht gesendet werden")

    # -- notifications / favourites ---------------------------------------------------
    # Vinted shows them on the PAGE /member/notifications (no JSON API seen in the browser), the data is embedded
    # in the HTML. The list is cut out of the page like the seller profiles; the key structure is recorded.

    async def notifications_raw(self, account_id: int) -> list[dict]:
        import re as _re

        from scraper.vinted_client import _NEXT_PUSH_RE

        # Bestätigt (Screenshot 14.11.): GET https://api.vinted.de/inbox-notifications/v1/notifications?page=1&per_page=20
        try:
            payload = await self._call(account_id, "GET", "/inbox-notifications/v1/notifications?page=1&per_page=20",
                                       gateway=True, record="notifications_gateway")
            lst = _first_list(payload, "notifications", "items", "entries", "data")
            if lst:
                self._last_notification_size = len(json.dumps(payload))
                self._last_notification_hints = ["gateway:inbox-notifications/v1"]
                self._last_notification_ctx = []
                return [n for n in lst if isinstance(n, dict)]
            self._last_notification_hints = ["gateway: Antwort ohne Liste, Schlüssel: %s" % (
                list(payload.keys())[:15] if isinstance(payload, dict) else type(payload).__name__)]
        except ManagedAccountError as exc:
            self._last_notification_hints = [f"gateway Fehler {exc.status}: {str(exc)[:100]}"]
        acc = await self._linked(account_id)
        try:
            html = await acc.get_html("/member/notifications")
        except VintedApiError as exc:
            raise ManagedAccountError(_vinted_message(exc), exc.status) from exc
        chunks = []
        for m in _NEXT_PUSH_RE.finditer(html):
            try:
                chunks.append(json.loads(m.group(1)))
            except ValueError:
                continue
        text = "".join(chunks) or html
        decoder = json.JSONDecoder()
        best: list = []
        for m in _re.finditer(r'"(notifications|notification_list|items)"\s*:\s*\[', text):
            try:
                arr, _ = decoder.raw_decode(text, m.end() - 1)
            except ValueError:
                continue
            if isinstance(arr, list) and arr and isinstance(arr[0], dict) and len(arr) > len(best):
                best = arr
        _record_structure("notifications_page", best[:3])
        self._last_notification_hints = sorted(set(_re.findall(r'"([A-Za-z_]*(?:notif|favour|favor)[A-Za-z_]*)"\s*:', text)))[:60]
        self._last_notification_size = len(text)
        ctx = []
        for mm in _re.finditer(r'favorisiert|favourited|als Favorit|notifications?"', text):
            w = text[max(0, mm.start() - 160): mm.end() + 160]
            w = _re.sub(r':\s*"[^"]*"', ':"…"', w)      # keep only key names, no values
            w = _re.sub(r'\d{3,}', '#', w)
            ctx.append(w)
            if len(ctx) >= 4:
                break
        self._last_notification_ctx = ctx
        return [n for n in best if isinstance(n, dict)]

    async def favourite_notifications(self, account_id: int) -> list[dict]:
        """Favoriten-Meldungen (entry_type 20: "<Name> hat deinen Artikel <Titel> favorisiert")."""
        import re as _re
        out = []
        for n in await self.notifications_raw(account_id):
            if n.get("entry_type") != 20:
                continue
            body = n.get("body") or ""
            # 09.12.: „<name> hat „<Titel>“ als Favorit gespeichert.“ (früher „… hat deinen Artikel <Titel> favorisiert“)
            mm = (_re.match(r"^(\S+) hat [„\"“](.+?)[“\"”] als Favorit", body)
                  or _re.match(r"^(\S+) hat deinen Artikel (.+?) (?:mit|favorisiert)", body))
            link = n.get("link") or ""
            # offering_id im Link = Vinted-Nummer der Person, die favorisiert hat (user_id ist man selbst)
            oid = _re.search(r"offering_id=(\d+)", link)
            out.append({
                "id": n.get("id"), "user_id": n.get("user_id"), "item_id": n.get("subject_id"),
                "user": mm.group(1) if mm else None, "title": mm.group(2) if mm else None,
                "text": body, "is_read": bool(n.get("is_read")),
                "updated_at": n.get("updated_at"), "offering_id": oid.group(1) if oid else None,
                "photo": n.get("small_photo_url"),
                "profile_url": f"https://www.vinted.de/member/{n.get('user_id')}" if n.get("user_id") else None,
            })
        return out

    async def open_inquiry(self, account_id: int, item_id: int | str, receiver_id: int | str) -> str:
        """Chat zu einem eigenen Artikel mit einer bestimmten Person öffnen (wie der Klick auf eine
        Favoriten-Meldung im Vinted-Web: initiator "seller_enters_notification"). Live geprüft 09.12.2026:
        POST api.<domain>/messaging/main/inquiries {item_ids:[id], receiver_id} -> {conversation_id (uuid),
        transaction_id, inquiry_id}. Gibt es den Chat schon, kommt derselbe zurück. Sendet selbst KEINE Nachricht."""
        payload = await self._call(account_id, "POST", "/messaging/main/inquiries",
                                   json_body={"item_ids": [str(item_id)], "receiver_id": str(receiver_id)},
                                   gateway=True, record="inquiry_create")
        cid = payload.get("conversation_id") if isinstance(payload, dict) else None
        if not cid:
            raise ManagedAccountError("Vinted hat keinen Chat geöffnet")
        return str(cid)

    async def probe_notifications(self, account_id: int) -> dict:
        """Which notification routes answer for this account (technical: key names only)."""
        out = {}
        for name, path in (("users_notifications", "/users/notifications"), ("inbox_notifications", "/inbox/notifications")):
            try:
                payload = await self._call(account_id, "GET", path, record=name)
                lst = _first_list(payload, "notifications", "items", "entries")
                out[path] = {"ok": True, "top_keys": list(payload.keys())[:15] if isinstance(payload, dict) else "list", "entries": len(lst)}
            except ManagedAccountError as exc:
                out[path] = {"ok": False, "error": str(exc)[:160], "status": exc.status}
        # Neu (Screenshot 14.11.): der Browser holt die Liste per GET .../notifications?page=1&per_page=20 (json, ~31 kB)
        # von einem Host "a..." = api.vinted.de. Genauer Pfad unbekannt -> Kandidaten probieren.
        for path in ("/inbox-notifications/v1/notifications?page=1&per_page=20",):
            try:
                payload = await self._call(account_id, "GET", path, gateway=True, record="notifications_gateway")
                lst = _first_list(payload, "notifications", "items", "entries")
                out["api:" + path] = {"ok": True, "top_keys": list(payload.keys())[:15] if isinstance(payload, dict) else "list", "entries": len(lst)}
            except ManagedAccountError as exc:
                out["api:" + path] = {"ok": False, "error": str(exc)[:160], "status": exc.status}
        return out

    # -- upload -------------------------------------------------------------------

    async def upload_photo(self, account_id: int, data: bytes, filename: str, content_type: str, temp_uuid: str) -> dict:
        def form() -> aiohttp.FormData:
            f = aiohttp.FormData()
            f.add_field("photo[type]", "item")
            f.add_field("photo[temp_uuid]", temp_uuid)
            f.add_field("photo[file]", data, filename=filename or "foto.jpg", content_type=content_type or "image/jpeg")
            return f

        payload = await self._call(account_id, "POST", "/photos", form_factory=form, record="photo_upload")
        photo = payload.get("photo", payload) if isinstance(payload, dict) else {}
        if not photo.get("id"):
            raise ManagedAccountError("Vinted hat das Foto nicht angenommen.")
        return {"id": photo["id"], "url": _photo_url(photo) or photo.get("url"),
                "suspicious": bool(photo.get("is_suspicious"))}

    async def create_item(self, account_id: int, form: dict, photo_ids: list[int], temp_uuid: str, *, draft: bool) -> dict:
        await self._fix_size(account_id, form)
        item = {
            "id": None,
            "currency": "EUR",
            "temp_uuid": temp_uuid,
            "title": form["title"],
            "description": form["description"],
            "brand_id": form.get("brand_id"),
            "brand": form.get("brand_title") or None,
            "size_id": form.get("size_id"),
            "catalog_id": form["catalog_id"],
            "isbn": None,
            "is_unisex": bool(form.get("is_unisex")),
            "status_id": form["status_id"],
            "video_game_rating_id": None,
            "price": form["price"],
            "package_size_id": form["package_size_id"],
            "shipment_prices": {"domestic": None, "international": None},
            "color_ids": form.get("color_ids") or [],
            "assigned_photos": [{"id": pid, "orientation": 0} for pid in photo_ids],
            "measurement_length": None,
            "measurement_width": None,
            "item_attributes": _item_attributes(form),
            "manufacturer": None,
            "manufacturer_labelling": None,
        }
        if draft:
            # Entwurf: Vinted erwartet die Daten unter "draft" (mit "item" kam „Es gibt ein Problem · [:draft]“, 12.12.)
            body = {"draft": item, "feedback_id": None, "parcel": None, "upload_session_id": temp_uuid}
        else:
            body = {"item": item, "feedback_id": None, "push_up": False, "parcel": None, "upload_session_id": temp_uuid}
        path = "/item_upload/drafts" if draft else "/item_upload/items"
        try:
            payload = await self._call(account_id, "POST", path, json_body=body, record="item_upload_draft" if draft else "item_upload")
        except ManagedAccountError as exc:
            logger.warning("Account Manager: Upload abgelehnt (Konto %s, Kategorie %s, Größe %s): %s",
                           account_id, form.get("catalog_id"), form.get("size_id"), exc)
            raise
        created = (payload.get("draft") or payload.get("item") or payload) if isinstance(payload, dict) else {}
        item_id = created.get("id")
        acc = await self._account(account_id)
        domain = acc.domain
        return {"id": item_id, "draft": draft,
                "url": created.get("url") or (f"https://www.{domain}/items/{item_id}" if item_id else None),
                # Bearbeiten-Seite (auch für Entwürfe) - „Im Vinted-Browser fertig machen“ öffnet sie dort
                "edit_url": f"https://www.{domain}/items/{item_id}/edit" if item_id else None}

    # -- hide / show / edit own items --------------------------------------------------------
    # The endpoints could not be live-tested: several known forms are tried in turn (404/405 = try the next),
    # the structure of every answer is recorded, and the result is verified by reading the item again.
    # "Highlight" (Hervorheben / bump) is a PAID Vinted feature and is deliberately NOT triggered from here.

    async def _hidden_state(self, account_id: int, item_id: int) -> bool | None:
        try:
            payload = await self._call(account_id, "GET", f"/items/{item_id}", record="item_detail")
        except ManagedAccountError:
            return None
        it = payload.get("item", payload) if isinstance(payload, dict) else {}
        return bool(it["is_hidden"]) if isinstance(it, dict) and "is_hidden" in it else None

    async def set_hidden(self, account_id: int, item_id: int, hidden: bool) -> dict:
        word = "hide" if hidden else "unhide"
        attempts = [
            ("POST", f"/items/{item_id}/{word}", {}),
            ("PUT", f"/items/{item_id}/{word}", {}),
            ("PUT", f"/items/{item_id}/is_hidden", {"is_hidden": hidden}),
            ("POST", f"/items/{item_id}/is_hidden", {"is_hidden": hidden}),
        ]
        last: ManagedAccountError | None = None
        for method, path, body in attempts:
            try:
                await self._call(account_id, method, path, json_body=body, record=f"item_{word}")
                break
            except ManagedAccountError as exc:
                last = exc
                if exc.status not in (404, 405):
                    raise
        else:
            raise ManagedAccountError(f"Vinted hat keine der bekannten Adressen akzeptiert ({last}).")
        state = await self._hidden_state(account_id, item_id)
        if state is not None and state != hidden:
            raise ManagedAccountError("Vinted hat geantwortet, aber der Artikel wurde nicht verändert.")
        return {"item_id": item_id, "hidden": hidden, "verified": state is not None}

    async def item_edit_data(self, account_id: int, item_id: int) -> dict:
        snap = await self.item_snapshot(account_id, item_id)
        f = snap["form"]
        return {"item_id": item_id, "title": f["title"], "description": f["description"], "price": f["price"],
                "state": snap["state"], "hidden": snap["hidden"], "photo_count": len(snap["photo_ids"]),
                "photos": snap.get("photos") or [],
                "editable": bool(f["title"] and f["catalog_id"] and f["status_id"] and f["package_size_id"] and snap["photo_ids"]),
                "missing": self._missing_fields({**snap, "photo_urls": snap["photo_urls"] or snap["photo_ids"]})}

    async def update_item(self, account_id: int, item_id: int, *, title: str, description: str, price: float,
                          package_size_id: int | None = None, photo_order: list | None = None,
                          new_photos: list[bytes] | None = None) -> dict:
        """Changes title/description/price (+ optional the photos). Everything else (category, brand, size,
        condition, attributes) is sent back unchanged.
        photo_order (09.12.): gewünschte Reihenfolge, Einträge "e:<foto-id>" (vorhandenes Foto behalten) oder
        "n:<index>" (neues Foto aus new_photos). Fehlt sie, bleiben die Fotos wie sie sind. Neue Fotos werden mit
        derselben upload_session (temp_uuid) hochgeladen, die danach beim Speichern mitgeht (wie beim Hochladen)."""
        key = (account_id, item_id)
        if key in self._reuploading:
            raise ManagedAccountError("Dieser Artikel wird gerade bearbeitet.")
        self._reuploading.add(key)
        try:
            snap = await self.item_snapshot(account_id, item_id)
            if package_size_id and not snap["form"].get("package_size_id"):
                snap["form"]["package_size_id"] = package_size_id
            if snap["state"]:
                raise ManagedAccountError(f"Der Artikel ist {snap['state']} und kann nicht bearbeitet werden.")
            f = snap["form"]
            missing = [n for k, n in (("catalog_id", "Kategorie"), ("status_id", "Zustand"), ("package_size_id", "Paketgröße")) if not f.get(k)]
            if missing or not snap["photo_ids"]:
                raise ManagedAccountError("Es fehlen Angaben, nichts wurde geändert: " + ", ".join(missing + ([] if snap["photo_ids"] else ["Foto-Kennungen"])))
            raw = snap["raw"]
            temp = new_upload_session()
            photo_ids = list(snap["photo_ids"])
            if photo_order is not None:
                photo_ids = await self._edit_photo_ids(account_id, snap["photo_ids"], photo_order, new_photos or [], temp)
            item = {
                "id": item_id, "currency": "EUR", "temp_uuid": temp, "title": title, "description": description,
                "brand_id": f.get("brand_id"), "brand": f.get("brand_title") or None, "size_id": f.get("size_id"),
                "catalog_id": f["catalog_id"], "isbn": raw.get("isbn"), "is_unisex": bool(f.get("is_unisex")),
                "status_id": f["status_id"], "video_game_rating_id": raw.get("video_game_rating_id"), "price": round(price, 2),
                "package_size_id": f["package_size_id"], "shipment_prices": {"domestic": None, "international": None},
                "color_ids": f.get("color_ids") or [],
                "assigned_photos": [{"id": pid, "orientation": 0} for pid in photo_ids],
                "measurement_length": raw.get("measurement_length"), "measurement_width": raw.get("measurement_width"),
                "item_attributes": raw.get("item_attributes") if isinstance(raw.get("item_attributes"), list) else [],
                "manufacturer": raw.get("manufacturer"), "manufacturer_labelling": raw.get("manufacturer_labelling"),
            }
            body = {"item": item, "feedback_id": None, "push_up": False, "parcel": None, "upload_session_id": temp}
            path = f"/item_upload/items/{item_id}"
            try:
                await self._call(account_id, "PUT", path, json_body=body, record="item_update")
            except ManagedAccountError as exc:
                if exc.status not in (404, 405):
                    raise
                await self._call(account_id, "POST", path, json_body=body, record="item_update_post")
            after = await self.item_snapshot(account_id, item_id)
            ok = after["form"]["title"] == title.strip() and abs((after["form"]["price"] or 0) - round(price, 2)) < 0.01
            if not ok:
                raise ManagedAccountError("Vinted hat geantwortet, aber die Änderung ist nicht sichtbar. Bitte auf Vinted prüfen.")
            photos_ok = None
            if photo_order is not None:
                photos_ok = len(after["photo_ids"]) == len(photo_ids)
                if not photos_ok:
                    raise ManagedAccountError(f"Text/Preis gespeichert, aber Vinted zeigt {len(after['photo_ids'])} statt "
                                              f"{len(photo_ids)} Fotos. Bitte auf Vinted prüfen.")
            return {"item_id": item_id, "title": after["form"]["title"], "price": after["form"]["price"],
                    "photo_count": len(after["photo_ids"]), "photos_checked": photos_ok}
        finally:
            self._reuploading.discard(key)

    async def _edit_photo_ids(self, account_id: int, current: list[int], order: list, new_photos: list[bytes],
                              temp: str) -> list[int]:
        """Endgültige Foto-Liste fürs Bearbeiten: vorhandene behalten/umsortieren/weglassen, neue hochladen."""
        known = {int(p) for p in current}
        result: list[int] = []
        uploaded: dict[int, int] = {}
        for entry in order:
            kind, _, val = str(entry).partition(":")
            try:
                n = int(val)
            except ValueError:
                raise ManagedAccountError(f"Ungültige Foto-Angabe: {entry}")
            if kind == "e":
                if n not in known:
                    raise ManagedAccountError("Ein Foto gehört nicht (mehr) zu diesem Artikel – bitte neu öffnen.")
                if n not in result:
                    result.append(n)
            elif kind == "n":
                if not 0 <= n < len(new_photos):
                    raise ManagedAccountError("Neues Foto fehlt – bitte nochmal auswählen.")
                if n not in uploaded:
                    res = await self.upload_photo(account_id, new_photos[n], f"foto{n + 1}.jpg", "image/jpeg", temp)
                    uploaded[n] = int(res["id"])
                result.append(uploaded[n])
            else:
                raise ManagedAccountError(f"Ungültige Foto-Angabe: {entry}")
        if not result:
            raise ManagedAccountError("Ein Artikel braucht mindestens 1 Foto.")
        if len(result) > 20:
            raise ManagedAccountError("Höchstens 20 Fotos.")
        return result

    # -- re-upload (delete + upload again, identical) --------------------------------------
    # Order is chosen so that nothing is lost: read item -> validate -> download photos ->
    # save a local backup -> upload photos as new -> ONLY THEN delete the old item -> create
    # the new one (2 tries). If creating fails after the delete, the backup can be re-published
    # with restore_backup(). Endpoints for reading/deleting are tried in several known forms and
    # their structure is recorded (see module docstring) because they could not be live-tested.

    async def _item_raw(self, account_id: int, item_id: int, *, own_only: bool = False) -> dict:
        """The item as Vinted returns it for the owner (edit data first, public detail as fallback).
        own_only: only the owner's edit data counts (= the item belongs to this account)."""
        payload: Any = None
        last_error: ManagedAccountError | None = None
        paths = [(f"/item_upload/items/{item_id}", "item_edit_data")]
        if not own_only:
            paths.append((f"/items/{item_id}", "item_detail"))
        for path, rec in paths:
            try:
                payload = await self._call(account_id, "GET", path, record=rec)
                break
            except ManagedAccountError as exc:
                last_error = exc
        if payload is None:
            if own_only:
                raise ManagedAccountError("Dieser Artikel gehört nicht zu deinem verknüpften Vinted-Konto "
                                          f"(oder ist nicht lesbar: {last_error}).")
            raise ManagedAccountError(f"Artikel {item_id} konnte nicht gelesen werden: {last_error}")
        it = payload.get("item", payload) if isinstance(payload, dict) else {}
        if not isinstance(it, dict) or not it:
            raise ManagedAccountError("Vinted hat keine Artikeldaten geliefert.")
        return it

    async def item_snapshot(self, account_id: int, item_id: int, *, own_only: bool = False) -> dict:
        """Everything needed to publish the item again exactly the same (no side effects)."""
        it = await self._item_raw(account_id, item_id, own_only=own_only)

        def num(*values: Any) -> int | None:
            for v in values:
                if isinstance(v, dict):
                    v = v.get("id")
                try:
                    if v is not None and str(v).strip() != "":
                        return int(v)
                except (TypeError, ValueError):
                    continue
            return None

        # Vinted now delivers condition and size only as item_attributes: [{"code": "condition", "ids": [2]}, ...]
        attributes = [a for a in it.get("item_attributes") or [] if isinstance(a, dict) and a.get("code")]
        attr = {a["code"]: a.get("ids") for a in attributes}

        def attr_id(code: str) -> int | None:
            ids = attr.get(code)
            return num(ids[0]) if isinstance(ids, list) and ids else None

        status_id = num(it.get("status_id"), it.get("condition_id")) or attr_id("condition")
        if status_id is None and isinstance(it.get("status"), str):
            status_id = next((c["id"] for c in CONDITIONS if c["title"].lower() == it["status"].strip().lower()), None)
        brand = it.get("brand_dto") if isinstance(it.get("brand_dto"), dict) else {}
        colors = it.get("color_ids")
        if not isinstance(colors, list):
            colors = [num(it.get("color1_id")), num(it.get("color2_id"))]
        colors = [int(c) for c in colors if c][:2]
        price = _price(it.get("price"))
        photo_urls = []
        photo_ids = []
        photos = []          # [{id, url}] in Vinted-Reihenfolge (zum Bearbeiten der Fotos)
        for p in it.get("photos") or []:
            if isinstance(p, dict):
                u = p.get("full_size_url") or p.get("url")
                if isinstance(u, str) and u.startswith("http"):
                    photo_urls.append(u)
                if num(p.get("id")) is not None:
                    photo_ids.append(num(p.get("id")))
                    thumbs = p.get("thumbnails") if isinstance(p.get("thumbnails"), list) else []
                    small = next((t.get("url") for t in thumbs if isinstance(t, dict) and t.get("type") in ("thumb310x430", "thumb364x428")), None)
                    photos.append({"id": num(p.get("id")), "url": small or (u if isinstance(u, str) else None)})
        state = None
        if it.get("is_closed") or it.get("item_closing_action") == "sold":
            state = "verkauft"
        elif it.get("is_reserved"):
            state = "reserviert"
        elif it.get("is_draft"):
            state = "ein Entwurf"
        form = {
            "title": (it.get("title") or "").strip(),
            "description": (it.get("description") or "").strip(),
            "catalog_id": num(it.get("catalog_id")),
            "status_id": status_id,
            "price": price["amount"] if price else None,
            "package_size_id": num(it.get("package_size_id"), it.get("package_size")),
            "brand_id": num(it.get("brand_id"), brand.get("id")),
            "brand_title": it.get("brand_title") or brand.get("title") or "",
            "size_id": num(it.get("size_id")) or attr_id("size"),
            "color_ids": colors,
            "is_unisex": bool(it.get("is_unisex")),
            "item_attributes": [{"code": a["code"], "ids": a.get("ids") or []} for a in attributes],
        }
        return {"item_id": item_id, "form": form, "photo_urls": photo_urls, "photo_ids": photo_ids, "photos": photos, "state": state,
                "hidden": bool(it.get("is_hidden")) if "is_hidden" in it else None, "raw": it}

    @staticmethod
    def _missing_fields(snap: dict) -> list[str]:
        f = snap["form"]
        labels = {"title": "Titel", "description": "Beschreibung", "catalog_id": "Kategorie", "status_id": "Zustand",
                  "price": "Preis", "package_size_id": "Paketgröße"}
        missing = [name for key, name in labels.items() if not f.get(key)]
        if not snap["photo_urls"]:
            missing.append("Fotos")
        return missing

    async def reupload_preview(self, account_id: int, item_id: int, package_size_id: int | None = None) -> dict:
        snap = await self.item_snapshot(account_id, item_id)
        if package_size_id and not snap["form"].get("package_size_id"):
            snap["form"]["package_size_id"] = package_size_id
        f = snap["form"]
        problems = self._missing_fields(snap)
        blocked = f"Der Artikel ist {snap['state']} und kann nicht neu hochgeladen werden." if snap["state"] else None
        return {"item_id": item_id, "title": f["title"], "price": f["price"], "photo_count": len(snap["photo_urls"]),
                "brand": f["brand_title"], "missing": problems, "blocked": blocked,
                "ready": not problems and not blocked}

    async def _download_photos(self, urls: list[str]) -> list[bytes]:
        out: list[bytes] = []
        for u in urls[:20]:
            try:
                async with self._session.get(u, headers={"User-Agent": USER_AGENT},
                                             timeout=aiohttp.ClientTimeout(total=30)) as resp:
                    if resp.status != 200:
                        raise ManagedAccountError(f"Foto nicht ladbar (HTTP {resp.status}).")
                    # content.read(n) liefert nur das, was GERADE da ist (oft nur ein Teil) -> abgeschnittene
                    # Fotos, Vinted zeigte sie halb grau (25.11.). Darum bis zum Ende lesen.
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in resp.content.iter_chunked(64 * 1024):
                        chunks.append(chunk)
                        size += len(chunk)
                        if size > 10 * 1024 * 1024:
                            break
                    data = b"".join(chunks)
                    expected = resp.content_length
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                raise ManagedAccountError(f"Foto nicht ladbar: {exc}") from exc
            if len(data) > 10 * 1024 * 1024 or len(data) < 500:
                raise ManagedAccountError("Ein Foto hat eine ungültige Größe.")
            if expected is not None and len(data) != expected:
                raise ManagedAccountError("Ein Foto wurde nicht vollständig geladen - nichts wurde gelöscht.")
            if not photo_complete(data):
                raise ManagedAccountError("Ein Foto ist beschädigt/unvollständig - nichts wurde gelöscht.")
            out.append(data)
        return out

    def _save_backup(self, account_id: int, item_id: int, form: dict, photos: list[bytes]) -> str:
        import os
        backup_id = f"{account_id}_{item_id}_{time.strftime('%Y%m%d-%H%M%S')}"
        folder = os.path.join(REUPLOAD_DIR, backup_id)
        os.makedirs(folder, exist_ok=True)
        for i, data in enumerate(photos):
            with open(os.path.join(folder, f"foto_{i:02d}.jpg"), "wb") as fh:
                fh.write(data)
        with open(os.path.join(folder, "artikel.json"), "w", encoding="utf-8") as fh:
            json.dump({"account_id": account_id, "item_id": item_id, "form": form, "photos": len(photos),
                       "status": "gesichert"}, fh, ensure_ascii=False, indent=1)
        return backup_id

    @staticmethod
    def _set_backup_status(backup_id: str, status: str, **extra: Any) -> None:
        import os
        path = os.path.join(REUPLOAD_DIR, backup_id, "artikel.json")
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            data.update(extra, status=status)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
        except (OSError, ValueError):
            logger.warning("Sicherungsstatus nicht gespeichert (%s)", backup_id)

    async def _delete_item(self, account_id: int, item_id: int) -> None:
        try:
            await self._call(account_id, "POST", f"/items/{item_id}/delete", json_body={}, record="item_delete")
        except ManagedAccountError as exc:
            if exc.status not in (404, 405):
                raise
            await self._call(account_id, "DELETE", f"/items/{item_id}", record="item_delete_alt")

    async def _publish(self, account_id: int, photos: list[bytes], *, fresh: bool = True) -> tuple[str, list[int]]:
        """Lädt die Fotos neu hoch. fresh: vorher als neue JPEG-Datei speichern (ohne Metadaten),
        so wie beim erneuten Speichern am Handy - die Datei ist dann nicht byte-gleich mit dem alten Foto."""
        temp_uuid = new_upload_session()
        ids = []
        suspicious = 0
        for i, data in enumerate(photos):
            if fresh:
                data = await asyncio.to_thread(fresh_jpeg, data)
            res = await self.upload_photo(account_id, data, f"foto_{i:02d}.jpg", "image/jpeg", temp_uuid)
            ids.append(res["id"])
            suspicious += bool(res.get("suspicious"))
        if suspicious:
            logger.warning("Neu hochladen: Vinted markiert %d von %d Fotos als verdächtig (is_suspicious)",
                           suspicious, len(photos))
        self.last_suspicious = suspicious
        return temp_uuid, ids

    async def _create_with_retry(self, account_id: int, form: dict, ids: list[int], temp_uuid: str) -> dict:
        last: Exception | None = None
        for attempt in range(2):
            try:
                return await self.create_item(account_id, form, ids, temp_uuid, draft=False)
            except ManagedAccountError as exc:
                last = exc
                if exc.status in (400, 422):      # Vinted rejects the content - retrying is pointless
                    break
                await asyncio.sleep(3)
        raise ManagedAccountError(str(last))

    async def fresh_description(self, form: dict) -> tuple[str, str]:
        from scraper.relist_text import fresh_description

        return await fresh_description(form.get("description") or "", title=form.get("title") or "",
                                       brand=form.get("brand_title") or "", ai=self.local_ai)

    @staticmethod
    def fresh_title(form: dict) -> str:
        from scraper.relist_text import fresh_title

        return fresh_title(form.get("title") or "", brand=form.get("brand_title") or "")

    async def reupload_item(self, account_id: int | str, item_id: int, package_size_id: int | None = None,
                            *, own_only: bool = False, wait_seconds: float | None = None,
                            description: str | None = None) -> dict:
        key = (account_id, item_id)
        if key in self._reuploading:
            raise ManagedAccountError("Dieser Artikel wird gerade neu hochgeladen.")
        self._reuploading.add(key)
        try:
            snap = await self.item_snapshot(account_id, item_id, own_only=own_only)
            if package_size_id and not snap["form"].get("package_size_id"):
                snap["form"]["package_size_id"] = package_size_id
            if snap["state"]:
                raise ManagedAccountError(f"Der Artikel ist {snap['state']} und kann nicht neu hochgeladen werden.")
            missing = self._missing_fields(snap)
            if missing:
                raise ManagedAccountError("Es fehlen Angaben, nichts wurde gelöscht: " + ", ".join(missing))
            form = dict(snap["form"])
            # Gleiche Beschreibung wie der gelöschte Artikel -> Vinted löscht das neue Inserat als
            # "doppeltes Angebot" (22.11. live). Darum immer umformulieren (vor dem Löschen!).
            original_description = form["description"]
            if description and description.strip():
                form["description"], how = description.strip(), "vorgegeben"
            else:
                form["description"], how = await self.fresh_description(form)
            form["original_description"] = original_description
            form["original_title"] = form["title"]
            form["title"] = self.fresh_title(form)                          # minimal anders, sonst evtl. "doppelt"
            photos = await self._download_photos(snap["photo_urls"])
            backup_id = self._save_backup(account_id, item_id, form, photos)   # alles lokal gesichert
            # Erst löschen, dann warten, dann die Fotos hochladen: Waren die Fotos schon hochgeladen,
            # während der alte Artikel noch online war, hat Vinted das neue Inserat als
            # "doppeltes Angebot" gelöscht (passiert am 17.11.).
            await self._delete_item(account_id, item_id)                     # point of no return
            self._set_backup_status(backup_id, "alt_geloescht")
            try:
                await asyncio.sleep(RELIST_WAIT_SECONDS if wait_seconds is None else wait_seconds)
                temp_uuid, ids = await self._publish(account_id, photos)
                created = await self._create_with_retry(account_id, form, ids, temp_uuid)
            except (ManagedAccountError, VintedAuthError, VintedApiError, aiohttp.ClientError) as exc:
                raise ManagedAccountError(
                    f"Der alte Artikel ist gelöscht, aber das neue Hochladen ist fehlgeschlagen ({exc}). "
                    f"Alles ist gesichert (Sicherung {backup_id}) und kann mit „Aus Sicherung hochladen“ wiederholt werden."
                ) from exc
            self._set_backup_status(backup_id, "fertig", new_item_id=created.get("id"))
            return {**created, "backup_id": backup_id, "old_item_id": item_id, "title": form["title"],
                    "suspicious_photos": self.last_suspicious, "description": form["description"],
                    "description_method": how}
        finally:
            self._reuploading.discard(key)

    async def relist_for_discord_user(self, discord_user_id: str | int, account: VintedAccount, item_id: int,
                                      description: str | None = None) -> dict:
        """/relist in Discord: Artikel mit dem EIGENEN /setup-Konto des Nutzers neu hochladen.
        Nur eigene Artikel (Bearbeitungsdaten müssen lesbar sein)."""
        key = f"d{discord_user_id}"
        self._external[key] = account
        return await self.reupload_item(key, item_id, own_only=True, description=description)

    async def restore_for_discord_user(self, discord_user_id: str | int, account: VintedAccount, backup_id: str) -> dict:
        key = f"d{discord_user_id}"
        self._external[key] = account
        return await self.restore_backup(key, backup_id)

    async def restore_backup(self, account_id: int | str, backup_id: str, *, force: bool = False) -> dict:
        import os
        import re
        if not re.fullmatch(r"d?\d+_\d+_\d{8}-\d{6}", backup_id) or not backup_id.startswith(f"{account_id}_"):
            raise ManagedAccountError("Ungültige Sicherung.")
        folder = os.path.join(REUPLOAD_DIR, backup_id)
        try:
            with open(os.path.join(folder, "artikel.json"), encoding="utf-8") as fh:
                meta = json.load(fh)
            photos = []
            for i in range(int(meta["photos"])):
                with open(os.path.join(folder, f"foto_{i:02d}.jpg"), "rb") as fh:
                    photos.append(fh.read())
        except (OSError, ValueError, KeyError) as exc:
            raise ManagedAccountError("Sicherung nicht lesbar.") from exc
        if meta.get("status") == "fertig" and not force:
            raise ManagedAccountError("Diese Sicherung wurde schon erfolgreich hochgeladen.")
        form = dict(meta["form"])
        if not form.get("original_description") or form["description"] == form["original_description"]:
            form["original_description"] = form.get("original_description") or form["description"]
            form["description"], _how = await self.fresh_description(form)   # sonst wieder "doppelt"
        if not form.get("original_title") or form.get("title") == form["original_title"]:
            form["original_title"] = form.get("original_title") or form.get("title") or ""
            form["title"] = self.fresh_title(form)
        temp_uuid, ids = await self._publish(account_id, photos)
        created = await self._create_with_retry(account_id, form, ids, temp_uuid)
        self._set_backup_status(backup_id, "fertig", new_item_id=created.get("id"))
        return {**created, "backup_id": backup_id, "title": form.get("title"), "description": form["description"]}

    def list_backups(self, account_id: int) -> list[dict]:
        import os
        out = []
        try:
            names = sorted(os.listdir(REUPLOAD_DIR), reverse=True)
        except OSError:
            return []
        for name in names:
            if not name.startswith(f"{account_id}_"):
                continue
            try:
                with open(os.path.join(REUPLOAD_DIR, name, "artikel.json"), encoding="utf-8") as fh:
                    meta = json.load(fh)
            except (OSError, ValueError):
                continue
            out.append({"backup_id": name, "title": (meta.get("form") or {}).get("title"),
                        "status": meta.get("status"), "photos": meta.get("photos")})
        return out[:30]

    # -- catalog data (public, cached) -----------------------------------------------

    async def _public(self, path: str, ttl: int = PUBLIC_CACHE_SECONDS, account_id: int | None = None) -> Any:
        """Katalog-Daten für das Upload-Formular (gleich für alle Konten -> gemeinsamer Zwischenspeicher).

        30.11.2026: Vinted gibt /item_upload/catalogs|colors|brands ohne Anmeldung nur noch mit 401 heraus
        -> dann über ein angemeldetes Konto laden (gewünschtes zuerst, sonst irgendein angemeldetes)."""
        hit = self._public_cache.get(path)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        data: Any = None
        status = 0
        if not self._public_needs_login:
            async with self._session.get(f"https://www.vinted.de/api/v2{path}", headers={
                "User-Agent": USER_AGENT, "Accept": "application/json", "Accept-Language": "de-DE,de;q=0.9",
            }, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                status = resp.status
                if status < 400:
                    data = await resp.json(content_type=None)
            if status in (401, 403):
                self._public_needs_login = True
        if data is None:
            if status >= 400 and status not in (401, 403):
                raise ManagedAccountError(f"Vinted-Daten nicht ladbar (HTTP {status})")
            data = await self._public_via_account(path, account_id)
        self._public_cache[path] = (time.time(), data)
        return data

    async def _public_via_account(self, path: str, account_id: int | None) -> Any:
        ids: list[int] = [account_id] if account_id is not None else []
        try:
            ids += [a["id"] for a in await self.list() if a.get("linked") and a["id"] not in ids]
        except Exception:
            pass
        last: Exception | None = None
        for aid in ids:
            try:
                return await self._call(aid, "GET", path)
            except (ManagedAccountError, VintedAuthError) as exc:
                last = exc
        if last is None:
            raise ManagedAccountError("Vinted gibt Kategorien/Marken/Farben nur mit Anmeldung heraus - "
                                      "bitte zuerst ein Konto verknüpfen.")
        raise ManagedAccountError(f"Vinted-Daten nicht ladbar: {last}")

    async def catalogs(self, account_id: int | None = None) -> list[dict]:
        """All leaf categories as a flat, searchable list."""
        data = await self._public("/item_upload/catalogs", account_id=account_id)
        out: list[dict] = []

        def walk(nodes: list, path: list[str]) -> None:
            for n in nodes or []:
                kids = n.get("catalogs") or []
                if kids:
                    walk(kids, path + [n.get("title", "")])
                else:
                    out.append({"id": n.get("id"), "title": n.get("title"), "path": " › ".join(path)})

        walk(data.get("catalogs") or [], [])
        return out

    async def brands(self, keyword: str, catalog_id: int | None = None, account_id: int | None = None) -> list[dict]:
        from urllib.parse import quote

        q = f"/item_upload/brands?keyword={quote(keyword)}" + (f"&category_id={catalog_id}" if catalog_id else "")
        data = await self._public(q, ttl=3600, account_id=account_id)
        return [{"id": b.get("id"), "title": b.get("title")} for b in (data.get("brands") or [])[:30]]

    async def colors(self, account_id: int | None = None) -> list[dict]:
        data = await self._public("/item_upload/colors", account_id=account_id)
        return [{"id": c.get("id"), "title": c.get("title"), "hex": c.get("hex")} for c in data.get("colors") or []]

    # 25.11.2026: Vinted hat für Damen-Kleidung neue Größen-Nummern (z. B. S = 1738 statt 3). Die alte Liste
    # /size_groups liefert weiter die alten Nummern -> Vinted lehnt den Upload ab („Größe“). Die echte Liste
    # des Upload-Formulars kommt von POST /item_upload/attributes (nur Abfrage, legt nichts an, live geprüft).
    # Herren-Größen haben dort dieselben Nummern wie früher.
    SIZE_CACHE_SECONDS = 6 * 3600

    async def _legacy_size_groups(self, account_id: int, catalog_id: int) -> list[dict]:
        payload = await self._call(account_id, "GET", f"/size_groups?catalog_ids={catalog_id}", record="size_groups")
        groups = []
        for g in _first_list(payload, "size_groups"):
            if isinstance(g, dict):
                sizes = [{"id": s.get("id"), "title": s.get("title")} for s in g.get("sizes") or [] if isinstance(s, dict)]
                if sizes:
                    groups.append({"id": g.get("id"), "title": g.get("caption") or g.get("title") or "", "sizes": sizes})
        return groups

    async def _attribute_size_groups(self, account_id: int, catalog_id: int) -> list[dict] | None:
        """Größen wie im Vinted-Upload-Formular (None = Abfrage ging nicht -> alte Liste benutzen)."""
        cache = self._size_cache
        hit = cache.get((account_id, catalog_id))
        if hit and time.time() - hit[0] < self.SIZE_CACHE_SECONDS:
            return hit[1]
        try:
            payload = await self._call(account_id, "POST", "/item_upload/attributes", record="item_upload_attributes",
                                       json_body={"attributes": [{"code": "category", "value": [catalog_id]}]})
        except ManagedAccountError as exc:
            logger.info("Account Manager: Größen über item_upload/attributes nicht ladbar (Kategorie %s): %s", catalog_id, exc)
            return None
        groups = _size_groups_from_attributes(payload)
        if groups is not None:
            cache[(account_id, catalog_id)] = (time.time(), groups)
        return groups

    async def sizes(self, account_id: int, catalog_id: int) -> dict:
        """{"groups": [...], "legacy": {alte Nummer: neue Nummer}} - legacy rechnet alte Vorlagen um."""
        groups = await self._attribute_size_groups(account_id, catalog_id)
        if groups is None:
            return {"groups": await self._legacy_size_groups(account_id, catalog_id), "legacy": {}}
        legacy: dict[int, int] = {}
        try:
            legacy = _map_legacy_sizes(await self._legacy_size_groups(account_id, catalog_id), groups)
        except ManagedAccountError:
            pass
        return {"groups": groups, "legacy": legacy}

    async def _fix_size(self, account_id: int, form: dict) -> None:
        """Alte Größen-Nummer (z. B. aus einer Vorlage) -> neue, sonst klare Meldung statt Vinted-Fehler."""
        size_id = form.get("size_id")
        if not size_id or not form.get("catalog_id"):
            return
        groups = await self._attribute_size_groups(account_id, int(form["catalog_id"]))
        if not groups:
            return
        valid = {s["id"] for g in groups for s in g["sizes"]}
        if int(size_id) in valid:
            return
        try:
            mapped = _map_legacy_sizes(await self._legacy_size_groups(account_id, int(form["catalog_id"])), groups).get(int(size_id))
        except ManagedAccountError:
            mapped = None
        if not mapped:
            raise ManagedAccountError("Die gewählte Größe gibt es bei Vinted in dieser Kategorie nicht mehr - bitte Größe neu wählen.")
        logger.info("Account Manager: alte Größe %s -> neue Größe %s (Kategorie %s)", size_id, mapped, form["catalog_id"])
        form["size_id"] = mapped
        form["item_attributes"] = [a for a in form.get("item_attributes") or [] if isinstance(a, dict) and a.get("code") != "size"]


_STATUS_DE = {
    "needs_action": "Aktion nötig", "completed": "Abgeschlossen", "cancelled": "Storniert", "canceled": "Storniert",
    "in_progress": "In Bearbeitung", "pending": "Ausstehend", "shipped": "Versendet", "delivered": "Zugestellt",
    "waiting": "Wartet", "refunded": "Erstattet", "failed": "Fehlgeschlagen",
}


def _status_text(value: Any) -> str:
    """Readable status: known English codes -> German; bare numbers are hidden (meaningless to the user)."""
    if not isinstance(value, str):
        return ""
    v = value.strip()
    if v.isdigit():
        return ""
    return _STATUS_DE.get(v.lower(), v)


_DONE_WORDS = ("abgeschlossen", "completed", "erfolgreich", "zugestellt", "delivered")
_CANCEL_WORDS = ("storniert", "cancel", "erstattet", "refunded", "failed", "fehlgeschlagen", "abgebrochen")
_TODO_WORDS = ("versandschein", "versenden", "sende ", "verschicke", "needs_action", "aktion nötig", "label")


def _order_stage(user_status: str, status: str) -> str:
    """Grobe Einordnung für Filter/Farben im Dashboard: todo | running | done | cancelled."""
    u = (user_status or "").lower()
    t = (status or "").lower()
    if u in ("cancelled", "canceled", "refunded", "failed") or any(w in t for w in _CANCEL_WORDS):
        return "cancelled"
    if u == "completed" or any(w in t for w in _DONE_WORDS):
        return "done"
    if u == "needs_action" or any(w in t for w in _TODO_WORDS):
        return "todo"
    return "running"


# Sendungs-Status (Vinteds Web-Code): 1 neu, 100/150 vor dem Schein, 200 Schein wird erstellt,
# 210 Schein FEHLGESCHLAGEN, 220 erstellt, 230 an Verkäufer geschickt, ab 250 unterwegs/zugestellt/storniert.
LABEL_PROCESSING, LABEL_FAILED, LABEL_PROCESSED = 200, 210, 220
LABEL_WAITS = (2, 3, 3, 4, 5, 6, 6, 6)      # ~35 s warten, bis Vinted den Schein fertig hat


def _label_order_body(options: Any, drop_off_type: str | None, label_type: str | None) -> dict:
    """Nutzlast für „Versandschein anfordern“ - genau wie Vinteds Web-Seite (Code vom 25.11.2026):
    * drop_off_type nur, wenn label_options mehrere Abgabe-Arten (Paketshop/Abholung) anbietet, sonst null;
    * label_type nur, wenn es mehrere Schein-Arten (PDF/QR/Code) gibt, sonst null (Vinted nimmt den Standard);
    * reusable_package_selected nur, wenn wiederverwendbare Verpackung angeboten wird (dann false);
    * pick_up_date weglassen (Abholtermine gehen nur in der App).
    Ohne label_options -> schlichteste Anfrage (wie die Web-Seite, wenn sie keine Optionen hat)."""
    lo = options.get("label_options") if isinstance(options, dict) and isinstance(options.get("label_options"), dict) else None
    drop_offs = [d for d in ((lo or {}).get("drop_offs") or []) if isinstance(d, dict)]
    opts = [o for d in drop_offs for o in (d.get("options") or []) if isinstance(o, dict)]
    drop_types = {str(d.get("type")) for d in drop_offs if d.get("type")}
    label_types = {str(t) for o in opts for t in (o.get("label_types") or [])}
    body: dict = {
        "drop_off_type": drop_off_type if len(drop_types) > 1 and drop_off_type in drop_types else None,
        "label_type": label_type if len(label_types) > 1 and label_type in label_types else None,
    }
    if any(o.get("free_reusable_packaging_available") for o in opts):
        body["reusable_package_selected"] = False
    return body


_LABEL_TYPE_DE = {"printable": "PDF zum Ausdrucken", "digital": "QR-Code (ohne Drucker)", "code": "Abgabe-Code (ohne Drucker)"}
_DROP_DE = {"point": "Im Paketshop abgeben", "home": "Abholung zu Hause"}


def _label_choices(options: Any) -> dict:
    """label_options -> Auswahl für das Dashboard: [{drop_off_type, label_type, title, description}]."""
    lo = options.get("label_options") if isinstance(options, dict) and isinstance(options.get("label_options"), dict) else {}
    choices: list[dict] = []
    for d in lo.get("drop_offs") or []:
        if not isinstance(d, dict):
            continue
        dtype = str(d.get("type") or "")
        for opt in d.get("options") or []:
            if not isinstance(opt, dict):
                continue
            types = [str(x) for x in (opt.get("label_types") or [])] or [""]
            for lt in types:
                if any(c["drop_off_type"] == dtype and c["label_type"] == lt for c in choices):
                    continue
                desc = [x for x in (opt.get("name"), opt.get("formatted_dimensions")) if x]
                if opt.get("requires_pickup_date"):
                    desc.append("Abholtermin nötig - bitte in der Vinted-App wählen")
                choices.append({
                    "drop_off_type": dtype, "label_type": lt,
                    "title": " · ".join(x for x in (_DROP_DE.get(dtype, dtype or "Versand"), _LABEL_TYPE_DE.get(lt, lt)) if x),
                    "description": " · ".join(str(x) for x in desc),
                    "needs_date": bool(opt.get("requires_pickup_date")),
                })
    choices.sort(key=lambda c: (c["drop_off_type"] != "point", ["printable", "digital", "code", ""].index(c["label_type"])
                                if c["label_type"] in ("printable", "digital", "code", "") else 9))
    carrier = lo.get("carrier") if isinstance(lo.get("carrier"), dict) else {}
    return {"carrier": carrier.get("name"), "title": lo.get("screen_title"), "info": lo.get("info_banner_text"),
            "choices": choices}


def _shape_options(options: Any) -> list[dict]:
    """Label options as simple {title, description} for the dashboard."""
    out = []
    lo = options.get("label_options") if isinstance(options, dict) else None
    if isinstance(lo, dict):
        carrier = (lo.get("carrier") or {}).get("name")
        if carrier:
            out.append({"title": f"Versanddienst: {carrier}", "description": ""})
        for d in lo.get("drop_offs") or []:
            for opt in (d.get("options") if isinstance(d, dict) else None) or []:
                if isinstance(opt, dict):
                    types = ", ".join(str(x) for x in (opt.get("label_types") or []))
                    out.append({"title": opt.get("name") or opt.get("type") or "Option",
                                "description": ("Schein: " + types) if types else ""})
        if out:
            return out
    for o in _first_list(options, "label_options", "options", "label_types"):
        if isinstance(o, dict):
            out.append({"title": o.get("title") or o.get("name") or o.get("type") or "Option",
                        "description": o.get("description") or o.get("body") or ""})
    return out


def photo_complete(data: bytes) -> bool:
    """True, wenn das Bild vollständig dekodierbar ist (abgeschnittene JPEGs -> False)."""
    import io

    try:
        from PIL import Image
    except ImportError:  # pragma: no cover
        return not data.startswith(b"\xff\xd8") or data.rstrip(b"\x00").endswith(b"\xff\xd9")
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
        return True
    except Exception:  # noqa: BLE001
        return False


def fresh_jpeg(data: bytes) -> bytes:
    """Foto als neue JPEG-Datei speichern (gedreht wie angezeigt, ohne EXIF/Metadaten).
    Klappt das nicht (kein Bild), bleibt das Original."""
    import io

    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(data)) as img:
            img = ImageOps.exif_transpose(img).convert("RGB")
            out = io.BytesIO()
            img.save(out, "JPEG", quality=92, optimize=True)
        return out.getvalue()
    except Exception:  # noqa: BLE001 - lieber das Original als gar nichts
        return data


def new_upload_session() -> str:
    return str(uuid.uuid4())

