"""🔄 Verfügbarkeit prüfen (Knopf unter jedem Treffer, 25.11.2026).

* Liest die Artikelseite LIVE (``VintedClient.item_status``: aktiv / reserviert / verkauft / gelöscht,
  aktueller Preis, Favoriten) - über die Ampel ``scraper/detail_gate.py`` mit Vorrang „user“.
* Viele drücken gleichzeitig auf denselben Treffer -> nur EIN Abruf; das Ergebnis gilt 20 s für alle.
* Die Antwort sieht nur der Klickende. Zusätzlich steht der Stand für ALLE in der Fußzeile des Treffers
  („⛔ Verkauft · geprüft 14:05“), damit niemand mehr einem verkauften Artikel hinterherläuft.
* Testphase (Regel: neue Community-Funktionen erst für Admins): Funktion ``verfuegbar`` ist Standard-AUS
  (``bot/features.py`` DEFAULT_OFF). Solange aus, gibt es den Knopf nur an Treffern von Dashboard-Filtern
  und Filtern des Besitzers, und nur Admins + Besitzer können ihn benutzen. Für alle: ``/admin funktion`` →
  🔄 → an.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

logger = logging.getLogger("bot.availability")

FEATURE = "verfuegbar"
RESULT_SECONDS = 20          # so lange gilt ein Ergebnis für alle (nicht jeder Klick = ein Abruf)
VISIBLE_SECONDS = 30         # Schalter-Zustand für die Knopf-Anzeige (heißer Pfad beim Versand)
OWNER_SECONDS = 300
WAIT_PAUSE_SECONDS = 25      # Vinted drosselt gerade -> so lange höchstens warten
TZ = ZoneInfo("Europe/Berlin")

_results: dict[str, tuple[float, dict]] = {}
_running: dict[str, asyncio.Future] = {}
_feature_off: tuple[float, bool] | None = None
_owner_cache: dict[str, tuple[float, bool]] = {}

# Fußzeilen-Zeile je Status (erstes Zeichen erkennt die Zeile beim nächsten Prüfen wieder)
FOOTER = {
    "active": "✅ Noch verfügbar",
    "reserved": "⏸️ Reserviert",
    "sold": "⛔ Verkauft",
    "deleted": "🗑️ Nicht mehr online",
}
FOOTER_MARKS = tuple(v.split(" ", 1)[0] for v in FOOTER.values())


def forget() -> None:
    """Nach ``/admin funktion`` sofort neu lesen."""
    global _feature_off
    _feature_off = None


async def _is_off() -> bool:
    global _feature_off
    now = time.monotonic()
    if _feature_off is not None and now - _feature_off[0] < VISIBLE_SECONDS:
        return _feature_off[1]
    from bot.features import switched_off

    off = await switched_off(FEATURE)
    _feature_off = (now, off)
    return off


async def _owner_cached(bot, user_id: str) -> bool:
    hit = _owner_cache.get(user_id)
    if hit and time.monotonic() - hit[0] < OWNER_SECONDS:
        return hit[1]
    from bot.community_commands import is_owner

    try:
        value = await is_owner(bot, user_id) if bot is not None else False
    except Exception:  # noqa: BLE001
        value = False
    _owner_cache[user_id] = (time.monotonic(), value)
    return value


async def button_visible(bot, search_filter) -> bool:
    """Bekommt dieser Treffer den 🔄-Knopf? Freigegeben -> immer. Testphase -> nur Dashboard-/Besitzer-Filter."""
    try:
        if not await _is_off():
            return True
        owner = (getattr(search_filter, "discord_owner_id", None) or "").strip()
        if not owner:
            return True                 # Filter aus dem Dashboard = Admin
        return await _owner_cached(bot, owner)
    except Exception:  # noqa: BLE001 - Anzeige darf den Versand nie stören
        logger.debug("Sichtbarkeit 🔄 nicht feststellbar", exc_info=True)
        return False


def domain_of(url: str) -> str:
    host = url.split("/")[2] if url.startswith("http") and url.count("/") >= 2 else "www.vinted.de"
    return host[4:] if host.startswith("www.") else host


async def fetch(vinted, item_id: str, url: str) -> tuple[dict, float]:
    """(Status-Infos, Zeitpunkt time.time()). Gleichzeitige Klicks -> ein Abruf, 20 s für alle gültig."""
    key = str(item_id)
    hit = _results.get(key)
    if hit and time.time() - hit[0] < RESULT_SECONDS:
        return dict(hit[1]), hit[0]
    running = _running.get(key)
    if running is not None:
        info, when = await asyncio.shield(running)
        return dict(info), when
    fut: asyncio.Future = asyncio.get_running_loop().create_future()
    _running[key] = fut
    try:
        info = await vinted.item_status(key, domain_of(url), priority="user", wait_pause=WAIT_PAUSE_SECONDS)
        when = time.time()
        _results[key] = (when, info)
        if len(_results) > 2000:
            for k in list(_results)[:1000]:
                _results.pop(k, None)
        fut.set_result((info, when))
        return dict(info), when
    except BaseException as exc:
        if not fut.done():
            fut.set_exception(exc if isinstance(exc, Exception) else RuntimeError("abgebrochen"))
            fut.exception()   # als abgeholt markieren
        raise
    finally:
        _running.pop(key, None)


def _money(value: float | None, currency: str = "EUR") -> str:
    if value is None:
        return "?"
    sign = "€" if (currency or "EUR").upper() == "EUR" else (currency or "")
    return f"{value:.2f}".replace(".", ",") + f" {sign}"


def answer_text(info: dict, *, title: str, url: str, old_price: float | None, currency: str = "EUR",
                when: float | None = None, shared: bool = False) -> str:
    status = info.get("status") or "unknown"
    name = (title or "Artikel")[:80]
    if status == "active":
        lines = [f"🟢 **Noch verfügbar** – {name}"]
        price = info.get("price")
        if price is not None and old_price is not None and abs(price - old_price) >= 0.01:
            arrow = "📉 günstiger" if price < old_price else "📈 teurer"
            lines.append(f"💰 Preis jetzt **{_money(price, currency)}** (beim Treffer {_money(old_price, currency)}, "
                         f"{arrow})")
        elif price is not None:
            lines.append(f"💰 Preis {_money(price, currency)} (unverändert)")
        if info.get("favourites"):
            lines.append(f"❤️ {info['favourites']} Favoriten – schnell sein lohnt sich.")
        lines.append(f"👉 [Zum Inserat]({url})")
    elif status == "reserved":
        lines = [f"🟡 **Reserviert** – {name}",
                 "Jemand ist gerade beim Kaufen bzw. der Verkäufer hat ihn reserviert. "
                 "Er kann wieder frei werden – später nochmal prüfen."]
    elif status == "sold":
        lines = [f"🔴 **Verkauft** – {name}", "Leider schon weg."]
    elif status == "deleted":
        lines = [f"⚫ **Nicht mehr online** – {name}", "Der Verkäufer hat das Inserat gelöscht oder versteckt."]
    else:
        lines = [f"❓ **Status unklar** – {name}",
                 f"Vinted hat die Seite ohne Status geschickt. Selbst nachsehen: [Zum Inserat]({url})"]
    stamp = int(when or time.time())
    lines.append(f"-# Stand <t:{stamp}:T> · live von Vinted" + (" · steht jetzt für alle unter dem Treffer"
                                                                if shared else ""))
    return "\n".join(lines)


def footer_line(status: str, when: float | None = None) -> str | None:
    head = FOOTER.get(status)
    if head is None:
        return None
    clock = datetime.fromtimestamp(when or time.time(), TZ).strftime("%H:%M")
    return f"{head} · geprüft {clock} Uhr"


def with_footer_line(footer: str | None, line: str) -> str:
    """Ersetzt die alte 🔄-Zeile (falls da) oder stellt die neue oben drüber."""
    lines = (footer or "").split("\n") if footer else []
    idx = next((i for i, ln in enumerate(lines) if ln.startswith(FOOTER_MARKS)), None)
    if idx is None:
        lines.insert(0, line)
    else:
        lines[idx] = line
    return "\n".join(lines)[:2048]
