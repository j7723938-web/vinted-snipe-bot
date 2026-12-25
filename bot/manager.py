"""Owns the Discord bot's lifecycle so the token can be changed from the
dashboard at runtime - no container restart needed.

A new bot is logged in *first*; only if that succeeds is the old one shut
down and replaced, so a typo in the token never kills a working connection.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

import discord

from bot.client import NotifierBot

logger = logging.getLogger("bot.manager")

READY_TIMEOUT_SECONDS = 30


def clean_token(raw: str) -> str:
    token = (raw or "").strip().strip('"').strip("'")
    if token.lower().startswith("bot "):
        token = token[4:].strip()
    return token


class BotManager:
    def __init__(self, buyer=None, vinted=None) -> None:
        self.buyer = buyer
        self.vinted = vinted
        # set in backend/main.py, handed to every new bot (community commands /filter_*, /gewinn, /einstellungen)
        self.poller = None
        self.account_manager = None
        self.account_watcher = None
        self.bot: NotifierBot | None = None
        self.last_error: str | None = None
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    @property
    def is_online(self) -> bool:
        return bool(self.bot and self.bot.is_online)

    @property
    def uptime_seconds(self) -> float:
        return self.bot.uptime_seconds if self.bot else 0.0

    @property
    def bot_name(self) -> str | None:
        return str(self.bot.user) if self.bot and self.bot.user else None

    async def start(self, raw_token: str) -> str | None:
        """(Re)connects with `raw_token`. Returns None on success, otherwise a
        short German error message. On failure a previously working bot keeps running."""
        token = clean_token(raw_token)
        if not token:
            self.last_error = "Kein Bot-Token gesetzt"
            return self.last_error

        async with self._lock:
            new_bot = NotifierBot(buyer=self.buyer, vinted=self.vinted)
            new_bot.poller = self.poller
            new_bot.account_manager = self.account_manager
            new_bot.account_watcher = self.account_watcher
            try:
                await new_bot.login(token)
            except discord.LoginFailure:
                await self._safe_close(new_bot)
                self.last_error = "Bot-Token ungültig - bitte im Discord Developer Portal prüfen"
                logger.error(self.last_error)
                return self.last_error
            except Exception as exc:
                await self._safe_close(new_bot)
                self.last_error = f"Login fehlgeschlagen: {exc}"
                logger.exception("Discord login failed")
                return self.last_error

            await self._stop_locked()
            self.bot = new_bot
            self._task = asyncio.create_task(self._run(new_bot), name="discord-bot")

            try:
                await asyncio.wait_for(new_bot.wait_until_ready(), timeout=READY_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                self.last_error = f"Bot ist nach {READY_TIMEOUT_SECONDS}s noch nicht bereit (Netzwerk/Intents prüfen)"
                logger.warning(self.last_error)
                return self.last_error
            self.last_error = None
            return None

    async def start_with_retry(self, raw_token: str) -> None:
        """Like start(), but keeps retrying network failures (Pi just booted,
        router hiccup ...). Gives up only on an invalid token."""
        delay = 10
        while True:
            error = await self.start(raw_token)
            if error is None or "ungültig" in error or "Kein Bot-Token" in error:
                return
            logger.warning("Discord-Login fehlgeschlagen (%s) - neuer Versuch in %ss", error, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300)

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_locked()

    async def _run(self, bot: NotifierBot) -> None:
        try:
            await bot.connect(reconnect=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = f"Verbindung zu Discord beendet: {exc}"
            logger.exception("Discord connection ended unexpectedly")

    async def _stop_locked(self) -> None:
        bot, task = self.bot, self._task
        self.bot, self._task = None, None
        if bot is not None:
            await self._safe_close(bot)
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task

    @staticmethod
    async def _safe_close(bot: NotifierBot) -> None:
        try:
            if not bot.is_closed():
                await bot.close()
        except Exception:
            logger.exception("Error while closing Discord bot")
