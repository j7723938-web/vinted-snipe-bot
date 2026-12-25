"""Funktions-Schalter für die Community (23.11.2026).

Funktioniert etwas gerade nicht (Vinted hat eine Adresse geändert, Kasse mit Captcha gesperrt …),
sehen Mitglieder eine klare Meldung „… ist vorübergehend nicht verfügbar“ statt eines
Fehlers oder „Interaktion fehlgeschlagen“.

* Von Hand: ``/admin funktion`` schaltet eine Funktion aus/an (Einstellung ``feature_off:<name>`` = "1").
* Automatisch: ``mark_broken(name, grund)`` - z. B. wenn Vinted mit 404 antwortet; gilt eine Weile
  (Standard 30 min), danach wird es wieder versucht.
"""
from __future__ import annotations

import logging
import time

logger = logging.getLogger("bot.features")

FEATURES: dict[str, str] = {
    "autobuy": "🚀 Autobuy",
    "favorit": "❤️ Favorit",
    "angebot": "💸 Angebot",
    "verfuegbar": "🔄 Verfügbarkeit prüfen",
    "relist": "/relist",
    "gewinn": "/gewinn",
}

# Diese Funktionen sind AUS, bis ein Admin sie mit ``/admin funktion … an`` einschaltet (Einstellung "0").
# 🔄 Verfügbarkeit prüfen (25.11.): Testphase - Admins + Besitzer dürfen schon (bot/availability.py).
DEFAULT_OFF = {"verfuegbar"}

_broken: dict[str, tuple[float, str]] = {}   # name -> (bis wann, Grund)


def label(name: str) -> str:
    return FEATURES.get(name, name)


def mark_broken(name: str, reason: str = "", minutes: float = 30) -> None:
    if name not in _broken or _broken[name][0] < time.monotonic():
        logger.warning("Funktion %s vorübergehend nicht verfügbar (%d min): %s", name, minutes, reason)
    _broken[name] = (time.monotonic() + minutes * 60, reason)


def mark_ok(name: str) -> None:
    _broken.pop(name, None)


def broken_reason(name: str) -> str | None:
    hit = _broken.get(name)
    if hit and hit[0] > time.monotonic():
        return hit[1] or ""
    return None


async def switched_off(name: str) -> bool:
    from config.runtime import get_override

    try:
        value = await get_override(f"feature_off:{name}")
    except Exception:  # noqa: BLE001 - DB kurz weg -> lieber versuchen (Standard-aus bleibt aus)
        return name in DEFAULT_OFF
    if value in (None, ""):
        return name in DEFAULT_OFF
    return value == "1"


async def unavailable(name: str) -> str | None:
    """None = verfügbar, sonst der Text für das Mitglied."""
    if await switched_off(name):
        return unavailable_text(name)
    reason = broken_reason(name)
    if reason is not None:
        return unavailable_text(name, reason)
    return None


def unavailable_text(name: str, reason: str | None = None) -> str:
    text = f"⏳ **{label(name)}** ist gerade **vorübergehend nicht verfügbar**."
    if reason:
        text += f"\n-# Grund: {reason}"
    return text + "\nWir arbeiten dran - bitte später nochmal probieren."


async def status_lines() -> list[str]:
    lines = []
    for name, lab in FEATURES.items():
        if await switched_off(name):
            lines.append(f"⛔ {lab}: " + ("noch nicht freigegeben (`/admin funktion` → an)" if name in DEFAULT_OFF
                                          else "von Hand ausgeschaltet"))
        elif (reason := broken_reason(name)) is not None:
            lines.append(f"⏳ {lab}: gestört{f' ({reason})' if reason else ''}")
        else:
            lines.append(f"✅ {lab}")
    return lines


GENERIC_ERROR = ("⏳ Diese Funktion ist gerade **vorübergehend nicht verfügbar** (unerwarteter Fehler, "
                 "wurde gemeldet). Bitte später nochmal probieren.")


async def answer(interaction, text: str, **kwargs) -> None:
    """Antwortet privat - egal ob die Interaktion schon beantwortet/aufgeschoben ist."""
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True, **kwargs)
        else:
            await interaction.response.send_message(text, ephemeral=True, **kwargs)
    except Exception:  # noqa: BLE001 - Interaktion abgelaufen
        logger.debug("Antwort nicht zustellbar", exc_info=True)


def install_friendly_errors() -> None:
    """Fehler in Menüs/Formularen (discord.ui.View/Modal) -> freundliche Meldung statt
    „Interaktion fehlgeschlagen“. Klassen mit eigenem on_error behalten ihres."""
    import discord

    async def view_error(self, interaction, error, item=None) -> None:  # noqa: ANN001
        logger.error("Fehler in %s (%s)", type(self).__name__, type(item).__name__ if item else "-", exc_info=error)
        await answer(interaction, GENERIC_ERROR)

    async def modal_error(self, interaction, error) -> None:  # noqa: ANN001
        logger.error("Fehler im Formular %s", type(self).__name__, exc_info=error)
        await answer(interaction, GENERIC_ERROR)

    discord.ui.View.on_error = view_error
    discord.ui.Modal.on_error = modal_error
