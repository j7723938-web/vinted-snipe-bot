"""Sperr-Ruhe (20.12.2026, Nutzerwunsch „die Sperre muss weg gehen“).

Sperrt Vinteds Bot-Schutz (DataDome) den Server, fragt der Bot sonst weiter alle paar Sekunden an
(Suche, Inbox, Token, Radar …) - jede Anfrage hält die Sperre am Leben. Dieser Wächter hängt als
aiohttp-TraceConfig an den Sitzungen des Backends und sieht JEDE Anfrage an www./api.vinted.<tld>:

* 5 Antworten HTTP 403 hintereinander (ohne eine einzige normale Antwort dazwischen) = Sperre
  → Sperr-Ruhe: KEINE Anfrage geht mehr an Vinted (sofort Fehler `VintedQuiet`, ohne Netz).
* Ruhe 4 h → danach genau EINE Test-Anfrage. Wieder 403 → Ruhe 8 h, dann 16 h, dann je 24 h.
  Normale Antwort → Sperre vorbei, alles läuft wieder (Push aufs Handy).
* Zustand in `/app/data/block_guard.json` → ein Neustart/Neubau beendet die Ruhe nicht.

Kein Umgehen: es wird nur WENIGER angefragt (keine andere IP, keine Tricks).
Bilder (*.vinted.net) und alle anderen Dienste (Ollama, Discord, ntfy …) sind nicht betroffen.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import aiohttp

from scraper.account import VintedApiError
from scraper.vinted_client import VintedBlockedError

logger = logging.getLogger(__name__)

QUIET_STEPS_HOURS = (4, 8, 16, 24)
TRIGGER_403 = 5                 # so viele 403 hintereinander = Sperre
PROBE_TIMEOUT = 120             # Test-Anfrage hängt → nach 2 min darf die nächste testen
STATE_FILE = Path(os.environ.get("BLOCK_GUARD_FILE", "/app/data/block_guard.json"))

_VINTED_HOST = re.compile(r"^(?:www\.|api\.)?vinted\.[a-z]{2,3}(?:\.[a-z]{2})?$")


def is_vinted_host(host: str | None) -> bool:
    return bool(host) and bool(_VINTED_HOST.match(host.lower()))


class VintedQuiet(VintedBlockedError, VintedApiError):
    """Anfrage gar nicht erst gesendet - Sperr-Ruhe läuft. Ist zugleich VintedBlockedError (Suche/Radar
    pausieren) und VintedApiError mit status 403 (Konten/Account Manager melden „Bot-Schutz“)."""

    def __init__(self, message: str) -> None:
        RuntimeError.__init__(self, message)
        self.status = 403
        self.payload = {"bot_block": True, "quiet": True}


def _hhmm(ts: float) -> str:
    try:
        from zoneinfo import ZoneInfo
        from datetime import datetime
        return datetime.fromtimestamp(ts, ZoneInfo("Europe/Berlin")).strftime("%d.%m. %H:%M")
    except Exception:  # noqa: BLE001
        return time.strftime("%d.%m. %H:%M", time.localtime(ts))


class BlockGuard:
    def __init__(self, path: Path | None = STATE_FILE, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.clock = clock
        self.level = 0              # 0 = alles normal; ≥ 1 = Sperre bekannt (Ruhe oder Testphase)
        self.quiet_until = 0.0
        self.blocked_since = 0.0
        self.last_probe_at = 0.0
        self.consecutive_403 = 0
        self.probes = 0             # fehlgeschlagene Tests seit Beginn
        self._probe_started = 0.0
        self.notify: Callable[[str, str], Awaitable[None]] | None = None
        self._load()

    # -- Zustand ----------------------------------------------------------------------
    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            d = json.loads(self.path.read_text())
            self.level = int(d.get("level") or 0)
            self.quiet_until = float(d.get("quiet_until") or 0)
            self.blocked_since = float(d.get("blocked_since") or 0)
            self.last_probe_at = float(d.get("last_probe_at") or 0)
            self.probes = int(d.get("probes") or 0)
        except Exception:  # noqa: BLE001 - kaputte Datei = normal weiterlaufen
            logger.warning("Sperr-Ruhe: Zustandsdatei nicht lesbar - starte normal")

    def _save(self) -> None:
        if not self.path:
            return
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "level": self.level, "quiet_until": self.quiet_until, "blocked_since": self.blocked_since,
                "last_probe_at": self.last_probe_at, "probes": self.probes,
            }))
            tmp.replace(self.path)
        except Exception:  # noqa: BLE001
            logger.warning("Sperr-Ruhe: Zustand nicht gespeichert", exc_info=True)

    def status(self) -> dict:
        now = self.clock()
        quiet = self.quiet_until > now
        return {
            "active": self.level > 0,
            "quiet": quiet,
            "quiet_until": self.quiet_until or None,
            "quiet_left_s": int(self.quiet_until - now) if quiet else 0,
            "blocked_since": self.blocked_since or None,
            "level": self.level,
            "failed_probes": self.probes,
            "last_probe_at": self.last_probe_at or None,
            "next_step_hours": QUIET_STEPS_HOURS[min(self.level, len(QUIET_STEPS_HOURS) - 1)],
        }

    # -- Haken vor/nach jeder Anfrage -------------------------------------------------------
    def before(self, host: str | None) -> None:
        if not is_vinted_host(host) or self.level == 0:
            return
        now = self.clock()
        if self.quiet_until > now:
            raise VintedQuiet(
                f"Sperr-Ruhe wegen Vinteds Bot-Schutz bis {_hhmm(self.quiet_until)} Uhr - keine Anfragen an "
                "Vinted, damit die Sperre ablaufen kann.")
        if self._probe_started and now - self._probe_started < PROBE_TIMEOUT:
            raise VintedQuiet("Sperr-Ruhe: Test-Anfrage läuft gerade - bitte kurz warten.")
        self._probe_started = now
        self.last_probe_at = now
        logger.info("Sperr-Ruhe vorbei - EINE Test-Anfrage an %s", host)

    def after(self, host: str | None, status: int) -> None:
        if not is_vinted_host(host):
            return
        now = self.clock()
        if status == 403:
            if self.quiet_until > now:
                return                          # Nachzügler von vor der Ruhe
            if self.level > 0:
                self.probes += 1
                self._escalate(now, "Test-Anfrage wieder gesperrt (HTTP 403)")
                return
            self.consecutive_403 += 1
            if self.consecutive_403 >= TRIGGER_403:
                self.blocked_since = now
                self._escalate(now, f"{self.consecutive_403}× HTTP 403 hintereinander")
            return
        if status == 429 or status >= 500:
            if self.level > 0:
                self._probe_started = 0.0      # nicht eindeutig → nächste Anfrage testet erneut
            return
        # normale Antwort (2xx/3xx/404 …): Bot-Schutz hat durchgelassen
        self.consecutive_403 = 0
        if self.level > 0:
            hours = (now - self.blocked_since) / 3600 if self.blocked_since else 0
            logger.warning("Sperr-Ruhe beendet: Vinted antwortet wieder normal (HTTP %s) nach %.1f h", status, hours)
            self.level, self.quiet_until, self.blocked_since, self.probes, self._probe_started = 0, 0.0, 0.0, 0, 0.0
            self._save()
            self._push("✅ Vinted-Sperre ist vorbei",
                       f"Vinted antwortet wieder normal (nach {hours:.0f} h). Suche und Konten laufen wieder.")

    def _escalate(self, now: float, why: str) -> None:
        step = QUIET_STEPS_HOURS[min(self.level, len(QUIET_STEPS_HOURS) - 1)]
        first = self.level == 0
        self.level += 1
        self.quiet_until = now + step * 3600
        self.consecutive_403 = 0
        self._probe_started = 0.0
        self._save()
        logger.warning("Sperr-Ruhe: %s → %d h keine Anfragen an Vinted (bis %s Uhr)", why, step, _hhmm(self.quiet_until))
        if first:
            self._push("⏸️ Vinted-Sperre: Bot macht Pause",
                       f"Vinteds Bot-Schutz sperrt den Server. Der Bot fragt {step} h lang nichts mehr an "
                       f"(bis {_hhmm(self.quiet_until)} Uhr), damit die Sperre ablaufen kann. Danach testet er einmal.")

    def resume_now(self) -> None:
        """Dashboard-Knopf „Jetzt testen“: Ruhe sofort beenden - die nächste Anfrage ist der Test."""
        if self.level > 0:
            self.quiet_until = 0.0
            self._probe_started = 0.0
            self._save()
            logger.info("Sperr-Ruhe von Hand beendet - nächste Anfrage testet")

    def _push(self, title: str, text: str) -> None:
        if self.notify is None:
            return
        try:
            asyncio.get_running_loop().create_task(self._safe_push(title, text))
        except RuntimeError:
            pass

    async def _safe_push(self, title: str, text: str) -> None:
        try:
            await self.notify(title, text)  # type: ignore[misc]
        except Exception as exc:  # noqa: BLE001
            logger.warning("Sperr-Ruhe: Push fehlgeschlagen: %s", exc)

    # -- aiohttp ----------------------------------------------------------------------
    def trace_config(self) -> aiohttp.TraceConfig:
        tc = aiohttp.TraceConfig()

        async def on_start(_s: Any, _ctx: Any, params: Any) -> None:
            self.before(params.url.host)

        async def on_end(_s: Any, _ctx: Any, params: Any) -> None:
            self.after(params.url.host, params.response.status)

        tc.on_request_start.append(on_start)
        tc.on_request_end.append(on_end)
        return tc


class QuietLogFilter(logging.Filter):
    """Während der Ruhe melden Suche, Inbox, Token, Radar, Markt … sonst jede Minute „nicht geladen“.
    Zeilen mit „Sperr-Ruhe“ kommen je Logger höchstens alle 30 min durch (der Wächter selbst immer)."""

    def __init__(self, every: float = 1800.0) -> None:
        super().__init__()
        self.every = every
        self._last: dict[str, float] = {}

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == __name__:
            return True
        cached = getattr(record, "_quiet_ok", None)     # gleiche Zeile an mehreren Handlern: gleiche Entscheidung
        if cached is not None:
            return cached
        ok = self._decide(record)
        record._quiet_ok = ok
        return ok

    def _decide(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        if "Sperr-Ruhe" not in msg:
            return True
        now = time.monotonic()
        if now - self._last.get(record.name, -1e9) < self.every:
            return False
        self._last[record.name] = now
        return True


def install_log_filter() -> None:
    f = QuietLogFilter()
    for h in logging.getLogger().handlers:
        if not any(isinstance(x, QuietLogFilter) for x in h.filters):
            h.addFilter(f)


_guard: BlockGuard | None = None


def get_guard() -> BlockGuard:
    global _guard
    if _guard is None:
        _guard = BlockGuard()
    return _guard
