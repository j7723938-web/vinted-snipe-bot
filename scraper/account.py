"""
Linked Vinted account ("Kontoverknüpfung") via the browser's
``refresh_token_web`` cookie.

How Vinted's web session works (community research + Vinted's own JS bundle,
Nov 2026 - see docs/AUTOBUY.md):

* ``access_token_web``  - JWT cookie, valid ~1-2 h.
* ``refresh_token_web`` - cookie, valid ~7 days. **Rotates on every refresh**:
  the old one becomes invalid, and replaying an already-used token makes
  Vinted revoke the whole session. Therefore: refresh under a lock, and
  persist the new tokens *immediately*.
* Refresh = empty ``POST https://www.vinted.<tld>/web/api/auth/refresh`` with
  the cookies + the ``X-CSRF-Token`` constant from the web bundle.
* Authenticated REST calls go to ``https://www.vinted.<tld>/api/v2/...``.

The tokens are stored Fernet-encrypted in ``app_settings`` and are never
logged or returned by the API.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from dataclasses import asdict, dataclass, field
from http.cookies import SimpleCookie
from typing import Any

import aiohttp

from scraper.vinted_client import USER_AGENT, resolve_locale

logger = logging.getLogger("scraper.account")

# Constant from Vinted's web bundle (X-CSRF-Token interceptor). Can be
# overridden in .env (VINTED_CSRF_TOKEN) if Vinted rotates it.
DEFAULT_CSRF_TOKEN = "75f6c9fa-dc8e-4e52-a000-e09dd4084b3e"
REFRESH_WHEN_LESS_THAN_SECONDS = 15 * 60
KEEPALIVE_CHECK_SECONDS = 5 * 60


class VintedAuthError(RuntimeError):
    """Session invalid / expired - the user has to link the account again."""


class VintedApiError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload


_BOT_BLOCK_MARKERS = ("captcha-delivery", "datadome", "cf-chl", "just a moment")


def looks_like_bot_block(body: str, headers: Any = None) -> bool:
    """True, wenn eine 403-Antwort von Vinteds Bot-Schutz kommt (DataDome/Cloudflare-Seite) und nicht
    von Vinted selbst (z. B. abgelehnter Token = JSON ohne diese Merkmale)."""
    text = (body or "")[:20000].lower()
    if any(m in text for m in _BOT_BLOCK_MARKERS):
        return True
    if text.lstrip().startswith(("<!doctype", "<html")):
        return True             # Vinteds Anmelde-API antwortet sonst immer mit JSON
    try:
        if headers is not None:
            if headers.get("cf-mitigated"):     # Cloudflare-Prüfseite
                return True
    except Exception:           # noqa: BLE001 - nur Erkennung, nie Fehlerquelle
        return False
    return False


def _jwt_exp(token: str) -> float | None:
    try:
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        return float(json.loads(base64.urlsafe_b64decode(payload_b64)).get("exp"))
    except Exception:
        return None


def clean_cookie_value(raw: str, name: str) -> str:
    """Accepts the bare value, ``name=value`` or a whole copied cookie header."""
    value = (raw or "").strip().strip('"').strip("'")
    if f"{name}=" in value:
        for part in value.split(";"):
            part = part.strip()
            if part.startswith(f"{name}="):
                return part[len(name) + 1:].strip()
    return value


@dataclass
class AccountState:
    domain: str = "vinted.de"
    access_token: str = ""
    refresh_token: str = ""
    anon_id: str = ""
    user_id: int | None = None
    login: str | None = None
    linked_at: float | None = None
    last_refresh_at: float | None = None
    last_error: str | None = None
    extra_cookies: dict[str, str] = field(default_factory=dict)


class AccountStore:
    """Where one account's encrypted session lives. Default: a VintedLink row."""

    def __init__(self, discord_user_id: str) -> None:
        self.discord_user_id = discord_user_id

    async def load(self) -> dict | None:
        from backend.auth.security import decrypt_secret
        from database.models import VintedLink
        from database.session import session_scope

        async with session_scope() as db:
            row = await db.get(VintedLink, self.discord_user_id)
            stored = row.state_enc if row else ""
        return json.loads(decrypt_secret(stored)) if stored else None

    async def save(self, data: dict | None) -> None:
        from backend.auth.security import encrypt_secret
        from database.models import VintedLink
        from database.session import session_scope

        async with session_scope() as db:
            row = await db.get(VintedLink, self.discord_user_id)
            if data is None:
                if row is not None:
                    await db.delete(row)
                return
            enc = encrypt_secret(json.dumps(data))
            if row is None:
                db.add(VintedLink(discord_user_id=self.discord_user_id, state_enc=enc, pickup_points={}))
            else:
                row.state_enc = enc


class VintedAccount:
    def __init__(self, session: aiohttp.ClientSession, csrf_token: str = "", store: AccountStore | None = None) -> None:
        # The shared session must not mix account cookies into anonymous
        # scraping, so cookies are sent manually per request (DummyCookieJar).
        self._session = session
        self._csrf = csrf_token or DEFAULT_CSRF_TOKEN
        self._store = store
        self._state: AccountState | None = None
        self._refresh_lock = asyncio.Lock()
        self._loaded = False

    # -- persistence -------------------------------------------------------

    async def load(self) -> None:
        self._loaded = True
        if self._store is None:
            return
        try:
            data = await self._store.load()
            self._state = AccountState(**data) if data else None
        except Exception:
            logger.exception("Gespeichertes Vinted-Konto konnte nicht gelesen werden")
            self._state = None

    async def _save(self) -> None:
        if self._store is not None:
            await self._store.save(asdict(self._state) if self._state else None)

    # -- public state --------------------------------------------------------

    @property
    def is_linked(self) -> bool:
        return bool(self._state and self._state.refresh_token)

    @property
    def domain(self) -> str:
        return self._state.domain if self._state else "vinted.de"

    def status(self) -> dict:
        s = self._state
        if not s:
            return {"linked": False}
        exp = _jwt_exp(s.access_token) if s.access_token else None
        return {
            "linked": bool(s.refresh_token),
            "domain": s.domain,
            "user_id": s.user_id,
            "login": s.login,
            "linked_at": s.linked_at,
            "last_refresh_at": s.last_refresh_at,
            "access_token_expires_at": exp,
            "last_error": s.last_error,
        }

    async def link(self, *, refresh_token: str, access_token: str = "", domain: str = "vinted.de") -> dict:
        """Stores the tokens, refreshes once (proves the refresh token works and
        rotates it away from the browser copy) and reads the account name."""
        refresh_token = clean_cookie_value(refresh_token, "refresh_token_web")
        access_token = clean_cookie_value(access_token, "access_token_web")
        if len(refresh_token) < 20:
            raise VintedAuthError("Das sieht nicht wie ein refresh_token_web aus (zu kurz).")
        domain = (domain or "vinted.de").lower().removeprefix("https://").removeprefix("www.").strip("/")

        previous = self._state
        self._state = AccountState(domain=domain, access_token=access_token, refresh_token=refresh_token,
                                   linked_at=time.time())
        try:
            await self._ensure_anon_id()
            await self.refresh(force=True)
            me = await self.request("GET", "/users/current")
            user = me.get("user", me) if isinstance(me, dict) else {}
            self._state.user_id = user.get("id")
            self._state.login = user.get("login")
            self._state.last_error = None
            await self._save()
        except Exception:
            self._state = previous
            try:
                await self._save()  # refresh() may already have persisted the half-linked state
            except Exception:
                logger.exception("Konnte alten Kontozustand nicht wiederherstellen")
            raise
        logger.info("Vinted-Konto verknüpft: %s (%s)", self._state.login, domain)
        return self.status()

    async def unlink(self) -> None:
        self._state = None
        await self._save()
        logger.info("Vinted-Konto getrennt")

    # -- HTTP ----------------------------------------------------------------

    def _cookie_header(self) -> str:
        s = self._state
        assert s is not None
        cookies = dict(s.extra_cookies)
        if s.anon_id:
            cookies["anon_id"] = s.anon_id
        if s.access_token:
            cookies["access_token_web"] = s.access_token
        if s.refresh_token:
            cookies["refresh_token_web"] = s.refresh_token
        return "; ".join(f"{k}={v}" for k, v in cookies.items())

    def _headers(self, *, json_body: bool = False) -> dict[str, str]:
        s = self._state
        assert s is not None
        country = s.domain.split(".")[-1]
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
            "Locale": resolve_locale("gb" if country == "uk" else country),
            "X-CSRF-Token": self._csrf,
            "Origin": f"https://www.{s.domain}",
            "Referer": f"https://www.{s.domain}/",
            "Cookie": self._cookie_header(),
        }
        if s.anon_id:
            headers["X-Anon-Id"] = s.anon_id
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    def _absorb_cookies(self, resp: aiohttp.ClientResponse) -> bool:
        """Takes rotated tokens out of Set-Cookie. Returns True if a new refresh token came back."""
        s = self._state
        assert s is not None
        got_refresh = False
        for raw in resp.headers.getall("Set-Cookie", []):
            jar = SimpleCookie()
            try:
                jar.load(raw)
            except Exception:
                continue
            for name, morsel in jar.items():
                value = morsel.value
                if name == "access_token_web" and value:
                    s.access_token = value
                elif name == "refresh_token_web" and value:
                    s.refresh_token = value
                    got_refresh = True
                elif name == "anon_id" and value:
                    s.anon_id = value
                elif name in ("v_udt", "anonymous-iso-locale") and value:
                    s.extra_cookies[name] = value
        return got_refresh

    async def _ensure_anon_id(self) -> None:
        s = self._state
        assert s is not None
        if s.anon_id:
            return
        async with self._session.get(
            f"https://www.{s.domain}/", headers={"User-Agent": USER_AGENT, "Accept": "text/html"},
            timeout=aiohttp.ClientTimeout(total=20),
        ) as resp:
            await resp.read()
            jar = SimpleCookie()
            for raw in resp.headers.getall("Set-Cookie", []):
                try:
                    jar.load(raw)
                except Exception:
                    continue
            if "anon_id" in jar:
                s.anon_id = jar["anon_id"].value

    async def refresh(self, *, force: bool = False) -> None:
        if not self.is_linked:
            raise VintedAuthError("Kein Vinted-Konto verknüpft")
        token_before = self._state.access_token
        async with self._refresh_lock:
            s = self._state
            # Someone else refreshed while we waited for the lock.
            if not force and s.access_token and s.access_token != token_before:
                return
            if not force:
                exp = _jwt_exp(s.access_token) if s.access_token else None
                if exp and exp - time.time() > REFRESH_WHEN_LESS_THAN_SECONDS:
                    return

            url = f"https://www.{s.domain}/web/api/auth/refresh"
            async with self._session.post(
                url, headers=self._headers(json_body=True), data=b"{}",
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                body_text = await resp.text()
                rotated = self._absorb_cookies(resp)
                if resp.status == 403 and looks_like_bot_block(body_text, resp.headers):
                    # DataDome sperrt den Server (z. B. 18.12.2026) - der Token selbst ist in Ordnung.
                    # Nicht "Token neu kopieren" melden und last_error nicht überschreiben.
                    raise VintedApiError(
                        "Vinteds Bot-Schutz blockiert gerade die Token-Erneuerung vom Server (HTTP 403). "
                        "Das Konto bleibt verknüpft - später wird automatisch erneut versucht.",
                        status=403, payload={"bot_block": True},
                    )
                if resp.status in (400, 401, 403):
                    s.last_error = (
                        f"Token-Erneuerung abgelehnt (HTTP {resp.status}). Bitte refresh_token_web neu aus dem "
                        "Browser kopieren und das Konto neu verknüpfen."
                    )
                    await self._save()
                    raise VintedAuthError(s.last_error)
                if resp.status >= 400:
                    raise VintedApiError(f"Token-Erneuerung: HTTP {resp.status}", status=resp.status)

            # Some versions return the tokens in the body instead of Set-Cookie.
            try:
                body = json.loads(body_text) if body_text else {}
            except ValueError:
                body = {}
            if isinstance(body, dict):
                if body.get("access_token"):
                    s.access_token = body["access_token"]
                if body.get("refresh_token"):
                    s.refresh_token = body["refresh_token"]
                    rotated = True
            s.last_refresh_at = time.time()
            s.last_error = None
            await self._save()  # persist the rotated token right away
            logger.info("Vinted-Sitzung erneuert%s", "" if rotated else " (kein neuer Refresh-Token geliefert)")

    async def get_html(self, path: str, *, _retry: bool = True) -> str:
        """Authenticated GET of a normal vinted page (e.g. /member/notifications) - returns the HTML.
        Same cookies as the API calls; the page embeds its data as JSON (Next.js)."""
        if not self._loaded:
            await self.load()
        if not self.is_linked:
            raise VintedAuthError("Kein Vinted-Konto verknüpft")
        exp = _jwt_exp(self._state.access_token) if self._state.access_token else None
        if not exp or exp - time.time() < 60:
            await self.refresh()
        s = self._state
        headers = self._headers()
        headers["Accept"] = "text/html,application/xhtml+xml"
        async with self._session.get(f"https://www.{s.domain}{path}", headers=headers,
                                     timeout=aiohttp.ClientTimeout(total=30)) as resp:
            self._absorb_cookies(resp)
            status_code = resp.status
            text = await resp.text()
        if status_code == 401 and _retry:
            await self.refresh(force=True)
            return await self.get_html(path, _retry=False)
        if status_code in (401, 403):
            raise VintedApiError(f"Vinted hat die Seite nicht geliefert (HTTP {status_code}) - Sitzung abgelaufen oder Bot-Schutz.",
                                 status=status_code)
        if status_code >= 400:
            raise VintedApiError(f"Seite nicht ladbar (HTTP {status_code})", status=status_code)
        if "/member/register" in str(resp.url) or "/member/login" in str(resp.url):
            raise VintedAuthError("Vinted leitet auf die Anmeldung um - Konto bitte neu anmelden.")
        return text

    async def request(
        self, method: str, path: str, *, json_body: Any = None, gateway: bool = False, _retry: bool = True,
        form_factory: Any = None,
    ) -> Any:
        """Authenticated call to https://www.<domain>/api/v2<path>, or - with
        ``gateway=True`` - to Vinted's newer API host https://api.<domain><path>
        (used by the web app since ~11/2026 e.g. for /messaging/main/inquiries)."""
        if not self._loaded:
            await self.load()
        if not self.is_linked:
            raise VintedAuthError("Kein Vinted-Konto verknüpft - nutze /setup in Discord")
        exp = _jwt_exp(self._state.access_token) if self._state.access_token else None
        if not exp or exp - time.time() < 60:
            await self.refresh()

        s = self._state
        url = f"https://api.{s.domain}{path}" if gateway else f"https://www.{s.domain}/api/v2{path}"
        # form_factory: callable returning a fresh aiohttp.FormData (multipart, e.g. photo
        # upload) - a factory because FormData can only be sent once (401 -> retry).
        data: Any = json.dumps(json_body).encode() if json_body is not None else None
        headers = self._headers(json_body=data is not None)
        if form_factory is not None:
            data = form_factory()
        if gateway:
            headers["Platform"] = "web"
            headers["X-Next-App"] = "marketplace-web"
        async with self._session.request(
            method, url, headers=headers, data=data,
            timeout=aiohttp.ClientTimeout(total=60 if form_factory is not None else 20),
        ) as resp:
            self._absorb_cookies(resp)
            text = await resp.text()
            status_code = resp.status
        try:
            payload = json.loads(text) if text else {}
        except ValueError:
            payload = {"raw": text[:300]}

        if status_code == 401 and _retry:
            await self.refresh(force=True)
            return await self.request(method, path, json_body=json_body, gateway=gateway, _retry=False,
                                      form_factory=form_factory)
        if status_code == 401:
            raise VintedAuthError("Vinted meldet: nicht eingeloggt (401). Konto bitte neu verknüpfen.")
        if status_code == 403:
            raise VintedApiError(
                "Vinted hat die Anfrage blockiert (HTTP 403 - Bot-Schutz/Sicherheitsprüfung). "
                "Bitte direkt auf Vinted kaufen.", status=403, payload=payload,
            )
        if status_code >= 400 or (isinstance(payload, dict) and payload.get("code") not in (None, 0)):
            message = payload.get("message") if isinstance(payload, dict) else None
            raise VintedApiError(f"Vinted-Fehler (HTTP {status_code}): {message or str(payload)[:200]}",
                                 status=status_code, payload=payload)
        return payload


MAX_ACCOUNTS_PER_USER = 5


def base_user_id(key: str | int) -> str:
    """'123' and '123:2' (2nd account of the same Discord user) -> '123'."""
    return str(key).split(":", 1)[0]


class AccountRegistry:
    """Vinted accounts of Discord users (linked via /setup).

    A Discord user can link up to MAX_ACCOUNTS_PER_USER accounts. Storage keys (VintedLink row):
    1st account = "<discord-id>", further ones "<discord-id>:2", "<discord-id>:3" ...
    ``get(discord_id)`` returns the ACTIVE one (chosen with /konto, setting ``vinted_active:<id>``), so
    Autobuy, ❤️, 💸, /relist, /gewinn and the notifications automatically use the chosen account.
    A key with ":" (e.g. from the dashboard list) addresses exactly that account."""

    def __init__(self, session: aiohttp.ClientSession, csrf_token: str = "") -> None:
        self._session = session
        self._csrf = csrf_token
        self._accounts: dict[str, VintedAccount] = {}
        self._active: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def _load_key(self, key: str) -> VintedAccount:
        async with self._lock:
            account = self._accounts.get(key)
            if account is None:
                account = VintedAccount(self._session, self._csrf, AccountStore(key))
                await account.load()
                self._accounts[key] = account
        return account

    async def keys_for(self, discord_user_id: str | int) -> list[str]:
        """Storage keys of all accounts of this Discord user (slot order)."""
        from sqlalchemy import or_, select

        from database.models import VintedLink
        from database.session import session_scope

        uid = base_user_id(discord_user_id)
        async with session_scope() as db:
            keys = (await db.execute(select(VintedLink.discord_user_id).where(or_(
                VintedLink.discord_user_id == uid, VintedLink.discord_user_id.like(uid + ":%"))))).scalars().all()

        def slot(k: str) -> int:
            tail = k.split(":", 1)[1] if ":" in k else "1"
            return int(tail) if tail.isdigit() else 99

        return sorted(keys, key=slot)

    async def active_key(self, discord_user_id: str | int) -> str | None:
        """Key of the account Autobuy & co. use right now (None = no account)."""
        from config.runtime import get_override

        uid = base_user_id(discord_user_id)
        keys = await self.keys_for(uid)
        if not keys:
            return None
        wanted = self._active.get(uid)
        if wanted is None:
            wanted = (await get_override(f"vinted_active:{uid}")) or ""
            self._active[uid] = wanted
        return wanted if wanted in keys else keys[0]

    async def set_active(self, discord_user_id: str | int, key: str) -> None:
        from config.runtime import set_override

        uid = base_user_id(discord_user_id)
        if base_user_id(key) != uid or key not in await self.keys_for(uid):
            raise VintedAuthError("Dieses Konto gehört dir nicht (mehr).")
        self._active[uid] = key
        await set_override(f"vinted_active:{uid}", key)

    async def get(self, discord_user_id: str | int) -> VintedAccount | None:
        """Active linked account of this Discord user (or exactly this key if it contains ':'), or None."""
        key = str(discord_user_id)
        if ":" not in key:
            key = await self.active_key(key) or key
        account = await self._load_key(key)
        return account if account.is_linked else None

    async def get_key(self, key: str) -> VintedAccount | None:
        """Exactly this stored account (e.g. "123" = 1st account even if "123:2" is active)."""
        account = await self._load_key(str(key))
        return account if account.is_linked else None

    async def accounts(self, discord_user_id: str | int) -> list[dict]:
        """[{key, active, login, domain, ...status}] of all accounts of this Discord user."""
        active = await self.active_key(discord_user_id)
        out = []
        for key in await self.keys_for(discord_user_id):
            account = await self._load_key(key)
            if account.is_linked:
                out.append({"key": key, "active": key == active, **account.status()})
        return out

    async def link(self, discord_user_id: str | int, discord_name: str, *, refresh_token: str,
                   access_token: str = "", domain: str = "vinted.de", new_slot: bool = False) -> dict:
        """new_slot=False: replaces the ACTIVE account (or creates the first one).
        new_slot=True: adds another account (max. MAX_ACCOUNTS_PER_USER). The same Vinted account linked
        twice ends up in one slot (the older copy is removed, its pickup points are kept)."""
        from database.models import VintedLink
        from database.session import session_scope

        uid = base_user_id(discord_user_id)
        keys = await self.keys_for(uid)
        if new_slot and keys:
            if len(keys) >= MAX_ACCOUNTS_PER_USER:
                raise VintedAuthError(f"Du hast schon {len(keys)} Konten (höchstens {MAX_ACCOUNTS_PER_USER}). "
                                      "Entferne erst eins.")
            used = set(keys)
            key = next(k for k in [uid] + [f"{uid}:{n}" for n in range(2, MAX_ACCOUNTS_PER_USER + 2)] if k not in used)
        else:
            key = await self.active_key(uid) or uid
        account = await self._load_key(key)
        status = await account.link(refresh_token=refresh_token, access_token=access_token, domain=domain)
        old_points: dict = {}
        for other in keys:
            if other == key:
                continue
            acc = await self._load_key(other)
            if acc.is_linked and acc.status().get("user_id") and acc.status().get("user_id") == status.get("user_id"):
                old_points.update(await self.pickup_points(other))
                await self.unlink(other)          # same Vinted account twice -> keep only the new copy
        async with session_scope() as db:
            row = await db.get(VintedLink, key)
            if row is not None:
                row.discord_name = (discord_name or "")[:100]
                if old_points:
                    row.pickup_points = {**old_points, **dict(row.pickup_points or {})}
        if new_slot:
            await self.set_active(uid, key)       # a freshly added account is used right away
        return {**status, "key": key}

    async def unlink(self, discord_user_id: str | int) -> None:
        """Removes exactly this account (key with ':' = 2nd/3rd account; plain id = the 1st one)."""
        key = str(discord_user_id)
        account = self._accounts.pop(key, None) or VintedAccount(self._session, self._csrf, AccountStore(key))
        await account.unlink()

    async def list_links(self) -> list[dict]:
        from sqlalchemy import select

        from database.models import VintedLink
        from database.session import session_scope

        async with session_scope() as db:
            rows = (await db.execute(select(VintedLink).order_by(VintedLink.created_at))).scalars().all()
            items = [(r.discord_user_id, r.discord_name, dict(r.pickup_points or {})) for r in rows]
        result = []
        for uid, name, points in items:
            account = await self._load_key(uid)
            st = account.status() if account.is_linked else {"linked": False}
            result.append({"discord_user_id": uid, "discord_name": name, "pickup_points": points, **st})
        return result

    async def _points_key(self, discord_user_id: str | int) -> str:
        key = str(discord_user_id)
        return key if ":" in key else (await self.active_key(key) or key)

    async def pickup_points(self, discord_user_id: str | int) -> dict:
        """Pickup points of the (active) account; falls back to the user's other accounts per country
        (the pickup point depends on where you live, not on the account)."""
        from database.models import VintedLink
        from database.session import session_scope

        key = await self._points_key(discord_user_id)
        merged: dict = {}
        async with session_scope() as db:
            for other in reversed(await self.keys_for(key)):
                row = await db.get(VintedLink, other)
                if row is not None and other != key:
                    merged.update(dict(row.pickup_points or {}))
            row = await db.get(VintedLink, key)
            merged.update(dict(row.pickup_points or {}) if row else {})
        return merged

    async def set_pickup_point(self, discord_user_id: str | int, country: str, point: dict) -> None:
        from database.models import VintedLink
        from database.session import session_scope

        key = await self._points_key(discord_user_id)
        async with session_scope() as db:
            row = await db.get(VintedLink, key)
            if row is None:
                raise VintedAuthError("Kein Vinted-Konto verknüpft - erst /setup ausführen.")
            points = dict(row.pickup_points or {})
            points[country.upper()] = point
            row.pickup_points = points  # reassign so SQLAlchemy notices the JSON change

    async def keepalive_loop(self) -> None:
        """Keeps every linked session alive (refresh tokens only last ~7 days)."""
        from sqlalchemy import select

        from database.models import VintedLink
        from database.session import session_scope

        while True:
            try:
                async with session_scope() as db:
                    ids = list((await db.execute(select(VintedLink.discord_user_id))).scalars().all())
                for uid in ids:
                    account = await self._load_key(uid)    # every account, not only the active one
                    if not account.is_linked:
                        continue
                    try:
                        await account.refresh()
                    except VintedAuthError as exc:
                        logger.warning("Vinted-Konto von Discord-Nutzer %s: %s", uid, exc)
                    except Exception as exc:
                        logger.warning("Vinted-Sitzung von %s nicht erneuert: %s", uid, exc)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Keepalive-Durchlauf fehlgeschlagen")
            await asyncio.sleep(KEEPALIVE_CHECK_SECONDS)
