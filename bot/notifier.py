"""Implements `scraper.poller.NotifierProtocol` - the seam between "we found
a match" and "it's now in Discord". Kept separate from `bot.client` so the
retry/backoff policy lives in one obvious place."""

from __future__ import annotations

import asyncio
import logging

import discord

from bot.availability import button_visible
from bot.manager import BotManager
from bot.webhook_pool import DEFAULT_PER_CHANNEL, WebhookPool, bot_look
from bot.embeds import build_checkout_dm, build_embeds, build_view
from config import get_settings
from config.runtime import get_override
from database.models import SearchFilter
from filters.schemas import ParsedListing

logger = logging.getLogger("bot.notifier")

MAX_RETRIES = 3
RETRY_BACKOFF_SECONDS = 2.0


class _Once(set):
    def add_once(self, key: str) -> bool:
        if key in self:
            return False
        self.add(key)
        return True


class NotificationService:
    def __init__(self, manager: BotManager) -> None:
        self._manager = manager
        self._settings = get_settings()
        self._missing_notice = _Once()
        self._pool = WebhookPool()

    async def _hooks_per_channel(self) -> int:
        raw = await get_override("discord_webhooks_per_channel")
        try:
            return max(0, min(5, int(raw))) if raw not in (None, "") else DEFAULT_PER_CHANNEL
        except ValueError:
            return DEFAULT_PER_CHANNEL

    async def _send_spread(self, channel, *, embeds, view) -> str:
        """Schickt über den Absender (Bot oder einer seiner Webhooks), der gerade am ehesten frei ist.
        Webhook-Nachrichten tragen Name + Bild des Bots, Knöpfe funktionieren wie beim Bot."""
        bot = self._manager.bot
        hooks = []
        if bot is not None and bot.user is not None:
            try:
                hooks = await self._pool.hooks_for(channel, bot.user.id, await self._hooks_per_channel(),
                                                    wait=False, wait_max=0.6)
            except Exception:  # noqa: BLE001 - Webhooks sind nur ein Zusatz
                logger.exception("Webhooks für Kanal nicht verfügbar")
        idx = self._pool.pick(channel.id, len(hooks))
        started = asyncio.get_running_loop().time()

        def note(who: str) -> None:
            took = (asyncio.get_running_loop().time() - started) * 1000
            if took > 800:
                logger.info("Discord-Versand über %s dauerte %.0f ms (Kanal %s, %d Webhooks)", who, took,
                            channel.id, len(hooks))
        if idx >= 0:
            hook = hooks[idx]
            name, avatar = bot_look(channel)
            try:
                message = await hook.send(embeds=embeds, view=view, username=name, avatar_url=avatar, wait=True)
                self._pool.remember(message.id, hook)
                self._pool.stats["webhook"] += 1
                note(f"Webhook {idx + 1}")
                return str(message.id)
            except discord.NotFound:   # Webhook wurde im Kanal gelöscht -> neu anlegen beim nächsten Mal
                self._pool.forget_channel(channel.id)
            except discord.HTTPException as exc:
                logger.info("Webhook-Versand fehlgeschlagen (%s) - sende über den Bot", exc)
        message = await channel.send(embeds=embeds, view=view)
        self._pool.stats["bot"] += 1
        note("Bot")
        return str(message.id)

    async def _target_channel_ids(self) -> set[str]:
        """Alle Kanäle, in die Treffer gehen können: Filter-Kanäle, Standard-Kanal, private Kanäle."""
        from sqlalchemy import select
        from database.models import DiscordUserSettings
        from database.session import session_scope
        ids: set[str] = set()
        async with session_scope() as session:
            ids.update((await session.execute(select(SearchFilter.discord_channel_id))).scalars())
            for data in (await session.execute(select(DiscordUserSettings.data))).scalars():
                ids.add(str((data or {}).get("private_channel_id") or ""))
        ids.add(await self._default_channel_id() or "")
        return {i.strip() for i in ids if i and i.strip().isdigit()}

    async def prepare_webhooks(self, channel_ids: set[str] | None = None) -> int:
        """Legt fehlende Webhooks an (vor dem ersten Treffer). Gibt die Zahl neu geprüfter Kanäle zurück."""
        bot = self._manager.bot
        per_channel = await self._hooks_per_channel()
        if bot is None or bot.user is None or not bot.is_online or per_channel <= 0:
            return 0
        done = 0
        for cid in channel_ids if channel_ids is not None else await self._target_channel_ids():
            if self._pool.is_known(int(cid), per_channel):
                continue
            try:
                channel = await self._resolve_channel(cid)
                await self._pool.hooks_for(channel, bot.user.id, per_channel)
                done += 1
            except Exception as exc:  # noqa: BLE001 - Kanal weg/keine Rechte -> Bot sendet weiter allein
                logger.debug("Webhooks für Kanal %s nicht vorbereitet: %s", cid, exc)
        return done

    async def webhook_warmup_loop(self, every_seconds: float = 60.0) -> None:
        """Jede Minute: für neue Kanäle (neuer Filter, eigener Treffer-Kanal, anderer Kanal) Webhooks anlegen.
        23.11.: Solange der Bot nach dem Start noch nicht verbunden ist, alle 2 s versuchen (vorher erst nach
        60 s - bis dahin gingen alle Treffer nur über den Bot, ein Schub von 5 brauchte 2,3 s statt ~0,5 s)."""
        while True:
            bot = self._manager.bot
            if bot is None or bot.user is None or not self._manager.is_online:
                await asyncio.sleep(2.0)
                continue
            try:
                await self.prepare_webhooks()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("Webhook-Vorbereitung fehlgeschlagen")
            await asyncio.sleep(every_seconds)

    def is_ready(self) -> bool:
        return self._manager.is_online

    async def send_new_listing(
        self, listing: ParsedListing, search_filter: SearchFilter, db_listing_id: int
    ) -> str | None:
        channel_id = search_filter.discord_channel_id or await self._default_channel_id()
        if not channel_id:
            raise RuntimeError(
                f"Kein Discord-Kanal für Filter '{search_filter.name}' (und kein Standard-Kanal in den Einstellungen)."
            )

        try:
            channel = await self._resolve_channel(channel_id)
        except (discord.NotFound, discord.Forbidden):
            # community member deleted their private channel -> fall back to a private message
            owner = (search_filter.discord_owner_id or "").strip()
            bot = self._manager.bot
            if not owner.isdigit() or bot is None:
                raise
            user = bot.get_user(int(owner)) or await bot.fetch_user(int(owner))
            channel = await user.create_dm()
            if self._missing_notice.add_once(owner):
                await channel.send("ℹ️ Dein privater Treffer-Kanal ist weg - Treffer kommen jetzt hierher. "
                                   "Neuen Kanal anlegen: **/einstellungen** → 🔒 Mein Treffer-Kanal (auf dem Server).")
        embeds = build_embeds(listing, search_filter)
        view = build_view(listing, search_filter, db_listing_id, show_buy=bool(listing.seller_id),
                          show_avail=await button_visible(self._manager.bot, search_filter))

        last_exc: Exception | None = None
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                return await self._send_spread(channel, embeds=embeds, view=view)
            except discord.HTTPException as exc:
                last_exc = exc
                logger.warning("Discord send attempt %d/%d failed: %s", attempt, MAX_RETRIES, exc)
                await asyncio.sleep(RETRY_BACKOFF_SECONDS * attempt)
        raise RuntimeError(f"Giving up sending to Discord after {MAX_RETRIES} attempts") from last_exc

    async def update_listing_message(
        self, message_id: str, listing: ParsedListing, search_filter: SearchFilter, db_listing_id: int
    ) -> None:
        """Re-renders an already sent listing message (e.g. once description
        and upload time were fetched from the item page)."""
        channel_id = search_filter.discord_channel_id or await self._default_channel_id()
        channel = await self._resolve_channel(channel_id)
        view = build_view(listing, search_filter, db_listing_id, show_buy=bool(listing.seller_id),
                          show_avail=await button_visible(self._manager.bot, search_filter))
        hook = self._pool.sender_of(int(message_id))
        if hook is not None:   # vom Webhook geschickt -> nur er darf sie bearbeiten
            await hook.edit_message(int(message_id), embeds=build_embeds(listing, search_filter), view=view)
            return
        await channel.get_partial_message(int(message_id)).edit(embeds=build_embeds(listing, search_filter), view=view)

    async def send_autobuy_result(self, listing: ParsedListing, search_filter: SearchFilter, result) -> None:
        """Private message to the filter's autobuy user: confirm the payment
        (or why it failed)."""
        bot = self._manager.bot
        user_id = (search_filter.autobuy_discord_user_id or "").strip()
        if bot is None or not user_id:
            return
        if result.ok and result.checkout_url:
            embed, view = build_checkout_dm(
                title=listing.title, item_url=listing.url,
                image_url=listing.image_urls[0] if listing.image_urls else None,
                seller_login=listing.seller_login, result=result, auto=True,
                price_fallback=(f"{listing.total_price or listing.price_amount:.2f} {listing.price_currency}"
                                if listing.price_amount is not None else None),
            )
        else:
            embed = discord.Embed(
                title="⚠️ Autobuy fehlgeschlagen",
                description=f"**{listing.title[:200]}**\n{result.error}",
                url=listing.url, color=discord.Color.red(),
            )
            embed.set_footer(text=f"Filter: {search_filter.name}")
            view = discord.ui.View()
            view.add_item(discord.ui.Button(label="Inserat öffnen", style=discord.ButtonStyle.link, url=listing.url))
        try:
            await bot.send_checkout_dm(user_id, embed=embed, view=view)
        except discord.Forbidden:
            # DMs closed -> fall back to the filter channel with a mention
            channel_id = search_filter.discord_channel_id or await self._default_channel_id()
            if channel_id:
                channel = await self._resolve_channel(channel_id)
                await channel.send(content=f"<@{user_id}> (Privatnachrichten sind bei dir deaktiviert)",
                                   embed=embed, view=view)

    async def send_test_message(self, channel_id: str) -> str:
        channel = await self._resolve_channel(channel_id)
        embed = discord.Embed(
            title="✅ Test erfolgreich",
            description="Wenn du das hier siehst, sind Bot-Token und Kanal korrekt konfiguriert.",
            color=discord.Color.from_rgb(15, 110, 86),
        )
        message = await channel.send(embed=embed)
        return str(message.id)

    async def _default_channel_id(self) -> str:
        return (await get_override("discord_default_channel_id")) or self._settings.discord_default_channel_id

    async def _resolve_channel(self, channel_id: str):
        bot = self._manager.bot
        if bot is None or not bot.is_online:
            raise RuntimeError("Discord-Bot ist nicht verbunden - Bot-Token in den Einstellungen prüfen")
        try:
            numeric_id = int(channel_id)
        except ValueError as exc:
            raise RuntimeError(f"Ungültige Kanal-ID: {channel_id!r}") from exc
        channel = bot.get_channel(numeric_id)
        if channel is None:
            channel = await bot.fetch_channel(numeric_id)
        return channel
