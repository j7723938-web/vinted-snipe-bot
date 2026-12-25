"""Ampel für Artikel-/Verkäuferseiten (23.11.2026).

Vorher: alle Abrufe liefen gleichzeitig los (bis 8 Treffer × Artikel + Verkäufer, dazu Markt-
Statusprüfung und Reseller-Profile im Hintergrund). Vinted antwortete dann mit 429 und ALLE
Detailseiten waren 2 min gesperrt - auch für den 🔎-Knopf der Nutzer.

Jetzt:
* Abrufe laufen nacheinander mit kleinem Abstand (Treffer/Knopf 0,3 s, Hintergrund 2,5 s),
  Hintergrund-Abrufe warten, solange Treffer oder Knopfdrücke anstehen.
* Nach einer Drosselung: kurze Pause (90 s, bei Wiederholung länger, max. 10 min), danach
  20 min langsamer (Abstand ×3) und Hintergrund-Abrufe ganz aus - die wichtigen Abrufe
  bekommen das ganze Kontingent.
* Wer wichtig ist (Treffer, Knopf), darf eine kurze Pause abwarten statt sofort aufzugeben.

Es wird NICHTS an Vinteds Schutz vorbei gemacht - nur weniger und gleichmäßiger gefragt.
"""
from __future__ import annotations

import asyncio
import logging
import time

logger = logging.getLogger("scraper.detail_gate")

USER, HIT, BACKGROUND = "user", "hit", "background"

SPACING = {USER: 0.3, HIT: 0.3, BACKGROUND: 8.0}   # 18.12.: Hintergrund 2,5 -> 8 s (IP-Sperre)
SLOW_FACTOR = 3.0
SLOW_FOR_SECONDS = 20 * 60          # nach einer Drosselung so lange langsamer
BACKGROUND_OFF_SECONDS = 10 * 60    # ... und Hintergrund-Abrufe so lange aus
FIRST_COOLDOWN_SECONDS = 90
MAX_COOLDOWN_SECONDS = 600
STRIKE_RESET_SECONDS = 30 * 60      # so lange ohne Drosselung -> wieder bei 90 s anfangen


class GateClosed(Exception):
    """Detailseiten gerade pausiert (wird vom Client in VintedBlockedError übersetzt)."""


class DetailGate:
    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = asyncio.Lock()
        self._last = 0.0
        self._urgent_waiting = 0
        self.paused_until = 0.0
        self.last_block = -1e9
        self.strikes = 0
        self.stats = {"ok": 0, "blocked": 0, "skipped": 0}

    # -- Zustand ---------------------------------------------------------------

    def pause_left(self) -> float:
        return max(0.0, self.paused_until - self._clock())

    def slow(self) -> bool:
        return self._clock() - self.last_block < SLOW_FOR_SECONDS

    def status(self) -> dict:
        return {"pause_left": round(self.pause_left()), "slow": self.slow(), "strikes": self.strikes, **self.stats}

    def blocked(self, what: str = "") -> float:
        """Vinted hat gedrosselt (403/429). Gibt die Pausendauer zurück."""
        now = self._clock()
        if now < self.paused_until:   # gleichzeitige Abrufe melden dieselbe Drosselung - nur einmal zählen
            return self.paused_until - now
        self.strikes = self.strikes + 1 if now - self.last_block < STRIKE_RESET_SECONDS else 1
        cooldown = min(MAX_COOLDOWN_SECONDS, FIRST_COOLDOWN_SECONDS * 2 ** (self.strikes - 1))
        self.paused_until = now + cooldown
        self.last_block = now
        self.stats["blocked"] += 1
        logger.warning("Vinted drosselt Detailseiten (%s) - Pause %ds, danach %d min langsamer%s",
                       what or "HTTP 429", cooldown, SLOW_FOR_SECONDS // 60,
                       f" ({self.strikes}. Mal in Folge)" if self.strikes > 1 else "")
        return cooldown

    def ok(self) -> None:
        self.stats["ok"] += 1

    # -- Einlass ---------------------------------------------------------------

    async def enter(self, priority: str = HIT, *, wait_pause: float = 0.0) -> None:
        """Wartet, bis dieser Abruf dran ist. GateClosed, wenn pausiert (und länger als
        ``wait_pause`` Sekunden) bzw. bei Hintergrund-Abrufen kurz nach einer Drosselung."""
        left = self.pause_left()
        if left > 0:
            if left > wait_pause:
                self.stats["skipped"] += 1
                raise GateClosed(f"Detailseiten pausiert (Vinted-Drosselung, noch {left:.0f} s)")
            await asyncio.sleep(left)
        urgent = priority != BACKGROUND
        if not urgent and self._clock() - self.last_block < BACKGROUND_OFF_SECONDS:
            self.stats["skipped"] += 1
            raise GateClosed("Hintergrund-Abrufe nach Vinted-Drosselung kurz aus")
        if urgent:
            self._urgent_waiting += 1
        try:
            while True:
                if not urgent and self._urgent_waiting:
                    await asyncio.sleep(0.5)
                    continue
                async with self._lock:
                    if not urgent and self._urgent_waiting:
                        continue
                    if self.pause_left() > (wait_pause if urgent else 0):
                        self.stats["skipped"] += 1
                        raise GateClosed("Detailseiten pausiert (Vinted-Drosselung)")
                    spacing = SPACING.get(priority, SPACING[HIT]) * (SLOW_FACTOR if self.slow() else 1.0)
                    wait = max(self._last + spacing, self.paused_until) - self._clock()
                    if wait > 0:
                        await asyncio.sleep(wait)
                    self._last = self._clock()
                    return
        finally:
            if urgent:
                self._urgent_waiting -= 1
