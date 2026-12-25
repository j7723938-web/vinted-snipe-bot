"""Treffer über mehrere Absender pro Kanal verteilen (Bot + eigene Webhooks).

Warum: Discord lässt den Bot pro Kanal nur ~5 Nachrichten je 5 s senden. Teilen sich mehrere
Filter einen Kanal und kommen 4-6 Treffer auf einmal, wartete der letzte bis zu 3 s.
Jeder Webhook hat ein EIGENES Limit (~5 je 2 s) - mit Bot + 2 Webhooks gehen Schübe parallel raus.

Damit es aussieht wie der Bot: Webhook-Nachrichten bekommen Name und Bild des Bots auf dem
Server (Spitzname/Avatar). Die Webhooks legt der Bot selbst an ("application-owned"), darum
funktionieren die Knöpfe (❤️, 💸, 🚀, 🚫) - Klicks landen wie gewohnt beim Bot.

Braucht das Bot-Recht "Webhooks verwalten". Fehlt es (oder Privatnachricht), sendet wie bisher
nur der Bot. Einstellung ``discord_webhooks_per_channel`` (Standard 2, "0" = aus).

Neue Kanäle: ``NotificationService.webhook_warmup_loop`` legt die Webhooks für jeden Kanal, in den
ein Filter sendet (auch neue private Kanäle), schon VOR dem ersten Treffer an. Kommt trotzdem ein
Treffer in einen noch unbekannten Kanal, geht er sofort über den Bot und die Webhooks entstehen
im Hintergrund (kein Warten).

Namensfarbe: Discord färbt Namen nach der Rolle eines Mitglieds. Webhooks sind keine Mitglieder,
ihr Name ist darum immer weiß - das lässt sich über die Discord-Schnittstelle nicht ändern.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict

import discord

logger = logging.getLogger("bot.webhooks")

WEBHOOK_NAME = "Vinted Monitor Versand"
DEFAULT_PER_CHANNEL = 2
BOT_COST = 1.0          # 5 Nachrichten je 5 s  -> 1 s pro Nachricht
WEBHOOK_COST = 0.45     # 5 je 2 s (+ Puffer)
RETRY_AFTER_FAIL = 3600.0
MAX_REMEMBERED = 3000


class WebhookPool:
    def __init__(self) -> None:
        self._hooks: dict[int, list[discord.Webhook]] = {}
        self._failed_at: dict[int, float] = {}
        self._next_free: dict[tuple[int, int], float] = {}     # (Kanal, Absender-Index) -> frei ab
        self._sent_by: OrderedDict[int, discord.Webhook] = OrderedDict()   # Nachricht -> Webhook (für Bearbeiten)
        self.stats = {"bot": 0, "webhook": 0}
        self._locks: dict[int, asyncio.Lock] = {}
        self._bg: set[asyncio.Task] = set()
        self._loading: dict[int, asyncio.Task] = {}   # Kanal -> laufendes Laden im Hintergrund

    def is_known(self, channel_id: int, per_channel: int) -> bool:
        """Schon angelegt oder kürzlich fehlgeschlagen -> nichts mehr zu tun."""
        if len(self._hooks.get(channel_id, [])) >= per_channel:
            return True
        return time.monotonic() - self._failed_at.get(channel_id, -RETRY_AFTER_FAIL) < RETRY_AFTER_FAIL

    async def hooks_for(self, channel, bot_user_id: int, per_channel: int,
                        wait: bool = True, wait_max: float = 0.0) -> list[discord.Webhook]:
        """wait=False: fehlen die Webhooks noch, sofort [] (Bot sendet) und im Hintergrund anlegen.
        wait_max: so lange (s) trotzdem auf das Laden im Hintergrund warten - vorhandene Webhooks sind meist
        in ~0,3 s gelesen, dann geht schon der erste Schub über alle Absender."""
        if per_channel <= 0 or not isinstance(channel, discord.TextChannel):
            return []
        cid = channel.id
        if cid in self._hooks and len(self._hooks[cid]) >= per_channel:
            return self._hooks[cid][:per_channel]
        if time.monotonic() - self._failed_at.get(cid, -RETRY_AFTER_FAIL) < RETRY_AFTER_FAIL:
            return self._hooks.get(cid, [])[:per_channel]
        lock = self._locks.setdefault(cid, asyncio.Lock())
        if lock.locked():          # ein anderer Treffer legt sie gerade an -> kurz darauf warten, sonst Bot
            loading = self._loading.get(cid)
            if not wait and wait_max > 0 and loading is not None and not loading.done():
                await asyncio.wait({loading}, timeout=wait_max)
            return self._hooks.get(cid, [])[:per_channel]
        if not wait:
            task = self._loading.get(cid)
            if task is None or task.done():   # nur EIN Laden je Kanal, weitere Treffer warten darauf
                task = asyncio.create_task(self.hooks_for(channel, bot_user_id, per_channel), name=f"webhooks-{cid}")
                self._bg.add(task)
                self._loading[cid] = task
                task.add_done_callback(self._bg.discard)
            if wait_max > 0:
                await asyncio.wait({task}, timeout=wait_max)
            return self._hooks.get(cid, [])[:per_channel]
        async with lock:
            return await self._load(channel, bot_user_id, per_channel)

    async def _load(self, channel, bot_user_id: int, per_channel: int) -> list[discord.Webhook]:
        cid = channel.id
        try:
            existing = [w for w in await channel.webhooks()
                        if w.user is not None and w.user.id == bot_user_id and w.token and w.name == WEBHOOK_NAME]
            for extra in existing[per_channel:]:   # zu viele (z. B. nach einem Fehler) -> aufräumen
                try:
                    await extra.delete(reason="überzählig")
                    logger.info("Kanal %s: überzähligen Webhook gelöscht", cid)
                except discord.HTTPException:
                    pass
            existing = existing[:per_channel]
            while len(existing) < per_channel:
                existing.append(await channel.create_webhook(name=WEBHOOK_NAME, reason="Treffer schneller verteilen"))
                logger.info("Webhook für Kanal %s angelegt (%d/%d)", cid, len(existing), per_channel)
        except (discord.Forbidden, discord.HTTPException) as exc:
            self._failed_at[cid] = time.monotonic()
            logger.info("Kanal %s: keine Webhooks möglich (%s) - Treffer kommen nur über den Bot. "
                        "Tipp: dem Bot das Recht „Webhooks verwalten“ geben.", cid, exc)
            return self._hooks.get(cid, [])[:per_channel]
        self._hooks[cid] = existing
        return existing[:per_channel]

    def pick(self, channel_id: int, n_hooks: int) -> int:
        """-1 = Bot selbst, sonst Index des Webhooks. Wer am frühesten wieder frei ist, sendet."""
        now = time.monotonic()
        best, best_at = -1, None
        for idx in range(-1, n_hooks):
            free_at = self._next_free.get((channel_id, idx), 0.0)
            if best_at is None or free_at < best_at - 1e-9:
                best, best_at = idx, free_at
        cost = BOT_COST if best == -1 else WEBHOOK_COST
        self._next_free[(channel_id, best)] = max(now, best_at or 0.0) + cost
        return best

    def remember(self, message_id: int, hook: discord.Webhook) -> None:
        self._sent_by[message_id] = hook
        while len(self._sent_by) > MAX_REMEMBERED:
            self._sent_by.popitem(last=False)

    def sender_of(self, message_id: int) -> discord.Webhook | None:
        return self._sent_by.get(message_id)

    def forget_channel(self, channel_id: int) -> None:
        self._hooks.pop(channel_id, None)


def bot_look(channel) -> tuple[str | None, str | None]:
    """Name + Bild, wie der Bot auf diesem Server aussieht (Spitzname, Server-Avatar)."""
    me = getattr(getattr(channel, "guild", None), "me", None)
    if me is None:
        return None, None
    return me.display_name, me.display_avatar.url
