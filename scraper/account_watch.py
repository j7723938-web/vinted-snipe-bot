"""
Handy-Benachrichtigungen für den Vinted Account Manager.

Schaut alle paar Minuten bei jedem angemeldeten eigenen Konto nach
  * neuen/ungelesenen Nachrichten (Inbox, Seite 1) und
  * neu verkauften Artikeln (my_orders type=sold, Seite 1)
und schickt dafür eine Discord-Privatnachricht und (seit 03.12.2026, Nutzerwunsch) eine Push-Meldung über
die App „ntfy“ (ntfy.sh, Thema = `ntfy_topic` in den Einstellungen; das Thema ist der „Code“ für die App).
Gemeldet werden: neue Nachrichten, neue Angebote, Vinted-Hinweise (Versendet, Geliefert ...) und Verkäufe.
Nur lesen - es wird nie etwas auf Vinted geändert oder gesendet.

Beim allerersten Durchlauf eines Kontos wird nur der Ist-Zustand gemerkt (keine Flut alter Meldungen).
Einstellungen: AppSetting "account_notify" (JSON), Zustand: /app/data/account_watch.json.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("scraper.account_watch")

STATE_FILE = "/app/data/account_watch.json"
SETTINGS_KEY = "account_notify"
MIN_INTERVAL = 60
DEFAULT_INTERVAL = 120
MAX_REMEMBERED = 400
SOLD_RETRY_SECONDS = 30 * 60   # Verkäufe-Abfrage fehlgeschlagen -> so lange Pause (statt Fehler jede Minute)
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "http://localhost:8080")
# Handy öffnet das Dashboard über diese Adresse (iPhone akzeptiert das Zertifikat der IP-Adresse nicht)
PHONE_DASHBOARD_URL = os.environ.get("PHONE_DASHBOARD_URL", "http://localhost:8080")
NTFY_SERVER = "https://ntfy.sh"
_TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

DEFAULTS: dict[str, Any] = {"enabled": True, "messages": True, "offers": True, "sold": True, "discord": True,
                            "ntfy": True, "ntfy_topic": "", "discord_user_id": "", "interval": DEFAULT_INTERVAL}


def new_topic() -> str:
    return "vinted-" + secrets.token_hex(8)


@dataclass
class WatchEvent:
    kind: str                 # "message" | "offer" | "vinted" | "sold"
    account_id: int
    account_label: str
    title: str
    text: str
    photo: str | None = None
    ref: str = ""             # conversation id / transaction id
    target_user: str = ""     # community: Discord user whose OWN /setup account this is (DM only to them)
    domain: str = "vinted.de"


def normalize_settings(raw: Any) -> dict:
    out = dict(DEFAULTS)
    if isinstance(raw, dict):
        for key in ("enabled", "messages", "offers", "sold", "discord", "ntfy"):
            if key in raw:
                out[key] = bool(raw[key])
        uid = str(raw.get("discord_user_id") or "").strip()
        out["discord_user_id"] = uid if uid.isdigit() and len(uid) <= 25 else ""
        topic = str(raw.get("ntfy_topic") or "").strip()
        out["ntfy_topic"] = topic if _TOPIC_RE.match(topic) else ""
        try:
            out["interval"] = max(MIN_INTERVAL, min(3600, int(raw.get("interval") or DEFAULT_INTERVAL)))
        except (TypeError, ValueError):
            out["interval"] = DEFAULT_INTERVAL
    return out


def _trim(d: dict, limit: int = MAX_REMEMBERED) -> dict:
    if len(d) <= limit:
        return d
    keep = sorted(d.items(), key=lambda kv: str(kv[1] or ""))[-limit:]
    return dict(keep)


def diff_messages(seen: dict | None, conversations: list[dict]) -> tuple[list[dict], dict]:
    """Returns (new unread conversations, new seen-map). `seen` None = first run -> nothing reported."""
    first = seen is None
    seen = dict(seen or {})
    new = []
    for c in conversations:
        cid = str(c.get("id") or "")
        if not cid:
            continue
        stamp = str(c.get("updated") or "")
        if c.get("unread") and not first and seen.get(cid) != stamp:
            new.append(c)
        seen[cid] = stamp
    return new, _trim(seen)


def diff_sold(seen: list | None, orders: list[dict]) -> tuple[list[dict], list]:
    first = seen is None
    known = [str(x) for x in (seen or [])]
    known_set = set(known)
    new = []
    for o in orders:
        tid = str(o.get("transaction_id") or "")
        if not tid or tid in known_set:
            continue
        if not first:
            new.append(o)
        known.append(tid)
        known_set.add(tid)
    return new, known[-MAX_REMEMBERED:]


NTFY_TAGS = {"message": "speech_balloon", "offer": "label", "vinted": "package", "sold": "moneybag"}


def message_event(c: dict, aid: int, label: str, **extra: Any) -> WatchEvent:
    """Inbox-Eintrag -> Meldung: Angebot, Vinted-Hinweis (Versendet, Geliefert ...) oder normale Nachricht."""
    who = (c.get("other_user") or {}).get("login") or "Jemand"
    item = c.get("title") or ""
    last = c.get("last_message") or ""
    if c.get("is_offer"):
        kind, title = "offer", f"🏷️ Neues Angebot von {who}"
    elif c.get("is_system"):
        info = c.get("status_text") or last
        kind, title = "vinted", f"📦 Vinted: {info[:80] or 'Neuigkeit zu deiner Bestellung'}"
        last = f"Bestellung mit {who}"
    else:
        kind, title = "message", f"💬 Neue Nachricht von {who}"
    text = (item + ("\n" if item and last else "") + last)[:900]
    return WatchEvent(kind=kind, account_id=aid, account_label=label, title=title, text=text,
                      photo=c.get("photo"), ref=str(c.get("id") or ""), **extra)


def _money(price: Any) -> str:
    if isinstance(price, dict) and price.get("amount") is not None:
        try:
            return f"{float(price['amount']):.2f} {price.get('currency') or 'EUR'}".replace(".", ",")
        except (TypeError, ValueError):
            pass
    return ""


class AccountWatcher:
    def __init__(self, manager, notifier) -> None:
        self._mgr = manager
        self._notifier = notifier          # bot.notifier.NotificationService
        self._state: dict | None = None
        self.last_run: float | None = None
        self.last_error: str | None = None
        self.sent: int = 0
        self._sold_pause: dict[str, float] = {}   # Konto -> Verkäufe erst wieder ab (monotonic)
        self.registry = None               # scraper.account.AccountRegistry (/setup accounts), set in backend/main.py

    # -- settings / state ---------------------------------------------------------

    @staticmethod
    async def get_settings() -> dict:
        from config.runtime import get_override

        raw = await get_override(SETTINGS_KEY)
        try:
            cfg = normalize_settings(json.loads(raw) if raw else {})
        except ValueError:
            cfg = dict(DEFAULTS)
        if not cfg["ntfy_topic"]:          # erstes Mal: geheimes, zufälliges Thema für die ntfy-App anlegen
            cfg["ntfy_topic"] = new_topic()
            await AccountWatcher.save_settings(cfg)
        return cfg

    @staticmethod
    async def save_settings(data: dict) -> dict:
        from config.runtime import set_override

        clean = normalize_settings(data)
        if not clean["ntfy_topic"]:
            from config.runtime import get_override

            try:     # Thema bleibt erhalten, wenn das Formular es nicht mitschickt
                clean["ntfy_topic"] = normalize_settings(json.loads(await get_override(SETTINGS_KEY) or "{}"))["ntfy_topic"]
            except ValueError:
                pass
            clean["ntfy_topic"] = clean["ntfy_topic"] or new_topic()
        await set_override(SETTINGS_KEY, json.dumps(clean))
        return clean

    def _load_state(self) -> dict:
        if self._state is None:
            try:
                with open(STATE_FILE, encoding="utf-8") as fh:
                    data = json.load(fh)
                self._state = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                self._state = {}
        return self._state

    def _save_state(self) -> None:
        try:
            tmp = STATE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self._state or {}, fh)
            os.replace(tmp, STATE_FILE)
        except OSError:
            logger.warning("Benachrichtigungs-Zustand nicht gespeichert")

    # -- loop --------------------------------------------------------------------

    async def loop(self) -> None:
        await asyncio.sleep(30)                       # let the bot log in first
        while True:
            interval = DEFAULT_INTERVAL
            try:
                cfg = await self.get_settings()
                interval = cfg["interval"]
                await self.check_once(cfg)
            except asyncio.CancelledError:
                raise
            except Exception as exc:                 # never let the loop die
                self.last_error = str(exc)[:300]
                logger.exception("Konto-Benachrichtigungen: Durchlauf fehlgeschlagen")
            await asyncio.sleep(interval)

    async def check_once(self, cfg: dict) -> list[WatchEvent]:
        state = self._load_state()
        events: list[WatchEvent] = []
        managed = await self._mgr.list()
        if cfg["enabled"] and (cfg["messages"] or cfg["offers"] or cfg["sold"]):
            for acc in managed:
                if not acc.get("linked"):
                    continue
                await self._check_account(self._mgr, acc["id"], acc.get("label") or f"Konto {acc['id']}",
                                          state.setdefault(str(acc["id"]), {}), cfg["messages"], cfg["sold"], events,
                                          offers=cfg["offers"])
        await self._check_community(cfg, managed, state, events)
        self._save_state()
        for ev in events:
            sent = False
            if not ev.target_user and cfg.get("ntfy") and cfg.get("ntfy_topic"):
                try:                                   # eigene Konten -> Push über die ntfy-App
                    await self.send_ntfy(ev, cfg)
                    sent = True
                except Exception as exc:
                    self.last_error = f"ntfy fehlgeschlagen: {exc}"[:300]
                    logger.warning("ntfy-Benachrichtigung nicht gesendet: %s", exc)
            if ev.target_user or cfg.get("discord", True):
                try:
                    await self.send(ev, cfg)
                    sent = True
                except Exception as exc:
                    self.last_error = f"Senden fehlgeschlagen: {exc}"[:300]
                    logger.warning("Konto-Benachrichtigung nicht gesendet: %s", exc)
            if sent:
                self.sent += 1
        self.last_run = time.time()
        if events:
            logger.info("Konto-Benachrichtigungen: %d gesendet", len(events))
        return events

    async def _check_community(self, cfg: dict, managed: list[dict], state: dict, events: list[WatchEvent]) -> None:
        """Every Discord user who switched it on (/einstellungen) gets DMs for their OWN /setup account."""
        if self.registry is None:
            return
        from bot.community import users_with_notifications
        from scraper.user_accounts import view_for

        owner = await self._target_user(cfg) if cfg["enabled"] else ""
        managed_ids = {str(a.get("user_id")) for a in managed if a.get("linked") and a.get("user_id")}
        for uid, us in await users_with_notifications():
            try:
                acc = await self.registry.get(uid)
            except Exception as exc:
                logger.warning("Konto-Benachrichtigungen: Konto von Discord-Nutzer %s nicht geladen: %s", uid, exc)
                continue
            if acc is None:
                continue
            st_acc = acc.status()
            if uid == owner and str(st_acc.get("user_id")) in managed_ids:
                continue                                  # already covered by the Account-Manager pass (no doubles)
            label = st_acc.get("login") or "Dein Vinted-Konto"
            await self._check_account(view_for(self._mgr, acc), 0, label, state.setdefault(f"user:{uid}", {}),
                                      us["messages"], us["sold"], events, target_user=uid,
                                      domain=st_acc.get("domain") or "vinted.de")

    async def _check_account(self, mgr, aid: int, label: str, st: dict, messages: bool, sold: bool,
                             events: list[WatchEvent], *, target_user: str = "", domain: str = "vinted.de",
                             offers: bool | None = None) -> None:
        extra = {"target_user": target_user, "domain": domain}
        offers = messages if offers is None else offers
        if messages or offers:
            try:
                inbox = await mgr.inbox(aid)
                new, st["msgs"] = diff_messages(st.get("msgs"), inbox.get("conversations") or [])
                for c in new:
                    ev = message_event(c, aid, label, **extra)
                    if ev.kind == "vinted" and sold and str(c.get("status_text") or "").lower().startswith("verkauft"):
                        continue          # Verkauf wird schon als „💰 Artikel verkauft!“ gemeldet
                    if (ev.kind == "offer" and offers) or (ev.kind != "offer" and messages):
                        events.append(ev)
            except Exception as exc:
                logger.warning("Konto-Benachrichtigungen: Inbox von „%s“ nicht geladen: %s", label, exc)
            await asyncio.sleep(2)
        fail_key = f"{aid}:{target_user}"
        if sold and time.monotonic() < self._sold_pause.get(fail_key, 0.0):
            sold = False     # Verkäufe-Abfrage ging zuletzt schief -> 30 min Ruhe statt Fehler jede Minute
        if sold:
            try:
                orders = await mgr.orders(aid, "sold")
                self._sold_pause.pop(fail_key, None)
                new, st["sold"] = diff_sold(st.get("sold"), orders.get("orders") or [])
                for o in new:
                    who = (o.get("other_user") or {}).get("login")
                    price = _money(o.get("price"))
                    events.append(WatchEvent(
                        kind="sold", account_id=aid, account_label=label,
                        title="💰 Artikel verkauft!",
                        text="\n".join(x for x in [o.get("title") or "", price, f"Käufer: {who}" if who else "",
                                                   o.get("status") or ""] if x)[:900],
                        photo=o.get("photo"), ref=str(o.get("transaction_id") or ""), **extra))
            except Exception as exc:
                self._sold_pause[fail_key] = time.monotonic() + SOLD_RETRY_SECONDS
                text = str(exc)
                if "<html" in text.lower() or "<!doctype" in text.lower():
                    text = text.split("{", 1)[0].strip() + " (Vinted-Fehlerseite - Adresse geändert?)"
                logger.warning("Konto-Benachrichtigungen: Verkäufe von „%s“ nicht geladen: %s - nächster Versuch "
                               "in %d min", label, text[:200], SOLD_RETRY_SECONDS // 60)
            await asyncio.sleep(2)

    def reset_user(self, discord_user_id: str | int) -> None:
        """Forget what was seen for this user -> the next run only remembers the current state (no flood of old news)."""
        self._load_state().pop(f"user:{discord_user_id}", None)
        self._save_state()

    # -- sending -------------------------------------------------------------------

    async def _target_user(self, cfg: dict) -> str:
        if cfg.get("discord_user_id"):
            return cfg["discord_user_id"]
        # Fallback: the Discord user that is set for autobuy confirmations on a filter
        from sqlalchemy import select

        from database.models import SearchFilter
        from database.session import session_scope

        async with session_scope() as db:
            ids = (await db.execute(select(SearchFilter.autobuy_discord_user_id))).scalars().all()
        for uid in ids:
            if uid and str(uid).strip().isdigit():
                return str(uid).strip()
        return ""

    async def send(self, ev: WatchEvent, cfg: dict) -> None:
        import discord

        bot = self._notifier._manager.bot
        if bot is None or not bot.is_online:
            raise RuntimeError("Discord-Bot ist nicht verbunden")
        color = discord.Color.from_rgb(79, 174, 112) if ev.kind == "sold" else discord.Color.from_rgb(20, 160, 133)
        embed = discord.Embed(title=ev.title[:250], description=ev.text or None, color=color)
        if ev.photo and str(ev.photo).startswith("https://"):
            embed.set_thumbnail(url=ev.photo)
        view = discord.ui.View()
        if ev.target_user:                                  # community user: only to them, link to Vinted itself
            embed.set_footer(text=f"Dein Vinted-Konto · {ev.account_label} · aus: /einstellungen")
            path = "my_orders" if ev.kind == "sold" else "inbox"
            view.add_item(discord.ui.Button(label="Auf Vinted öffnen", style=discord.ButtonStyle.link,
                                            url=f"https://www.{ev.domain}/{path}"))
            await bot.send_checkout_dm(ev.target_user, embed=embed, view=view)
            return
        embed.set_footer(text=f"Account Manager · {ev.account_label}")
        tab = "sold" if ev.kind == "sold" else "messages"
        view.add_item(discord.ui.Button(label="Im Dashboard öffnen", style=discord.ButtonStyle.link,
                                        url=f"{DASHBOARD_URL}/konten?konto={ev.account_id}&tab={tab}"))
        user_id = await self._target_user(cfg)
        if user_id:
            try:
                await bot.send_checkout_dm(user_id, embed=embed, view=view)
                return
            except discord.Forbidden:
                logger.warning("Discord-Privatnachricht nicht erlaubt - sende in den Standard-Kanal")
        channel_id = await self._notifier._default_channel_id()
        if not channel_id:
            raise RuntimeError("Keine Discord-Nutzer-ID und kein Standard-Kanal eingestellt")
        channel = await self._notifier._resolve_channel(channel_id)
        # a server channel can be seen by community members -> no dashboard link there
        public_view = discord.ui.View()
        public_view.add_item(discord.ui.Button(label="Auf Vinted öffnen", style=discord.ButtonStyle.link,
                                               url="https://www.vinted.de/my_orders" if ev.kind == "sold"
                                               else "https://www.vinted.de/inbox"))
        await channel.send(content=f"<@{user_id}>" if user_id else None, embed=embed, view=public_view)

    async def send_ntfy(self, ev: WatchEvent, cfg: dict) -> None:
        import aiohttp

        tab = "sold" if ev.kind == "sold" else "messages"
        body = {
            "topic": cfg["ntfy_topic"],
            "title": ev.title[:200],
            "message": (ev.text or ev.title)[:900] + (f"\n· {ev.account_label}" if ev.account_label else ""),
            "tags": [NTFY_TAGS.get(ev.kind, "bell")],
            "priority": 4 if ev.kind in ("sold", "offer") else 3,
        }
        if ev.account_id:
            body["click"] = f"{PHONE_DASHBOARD_URL}/konten?konto={ev.account_id}&tab={tab}"
        async with aiohttp.ClientSession() as session:
            async with session.post(NTFY_SERVER, json=body, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status >= 300:
                    raise RuntimeError(f"ntfy antwortet {resp.status}: {(await resp.text())[:150]}")

    async def send_test(self) -> None:
        cfg = await self.get_settings()
        ev = WatchEvent(kind="message", account_id=0, account_label="Test",
                        title="✅ Test: Handy-Benachrichtigungen",
                        text="So sehen Meldungen zu neuen Nachrichten, Angeboten und Verkäufen aus.")
        errors, ok = [], False
        if cfg.get("ntfy") and cfg.get("ntfy_topic"):
            try:
                await self.send_ntfy(ev, cfg)
                ok = True
            except Exception as exc:
                errors.append(f"ntfy: {exc}")
        if cfg.get("discord", True):
            try:
                await self.send(ev, cfg)
                ok = True
            except Exception as exc:
                errors.append(f"Discord: {exc}")
        if errors or not ok:
            raise RuntimeError("; ".join(errors) or "ntfy und Discord sind beide aus")

    def status(self) -> dict:
        return {"last_run": self.last_run, "last_error": self.last_error, "sent": self.sent}
