"""Treffer auf Bot + Webhooks verteilen; Webhook-Nachrichten sehen aus wie der Bot."""
import asyncio
from types import SimpleNamespace

import discord

from bot import webhook_pool as wp


def test_burst_is_spread_over_bot_and_webhooks():
    pool = wp.WebhookPool()
    picks = [pool.pick(1, 2) for _ in range(6)]
    assert picks[0] == -1                       # erste Nachricht über den Bot selbst
    assert set(picks) == {-1, 0, 1}             # danach parallel über beide Webhooks
    assert picks.count(-1) <= 2                 # der Bot (langsamstes Limit) bekommt am wenigsten


def test_without_webhooks_only_bot():
    pool = wp.WebhookPool()
    assert [pool.pick(5, 0) for _ in range(3)] == [-1, -1, -1]


def test_remember_sender_for_edits():
    pool = wp.WebhookPool()
    hook = object()
    pool.remember(99, hook)
    assert pool.sender_of(99) is hook and pool.sender_of(1) is None


def test_bot_look_uses_server_nickname_and_avatar():
    me = SimpleNamespace(display_name="Vinted Sniper", display_avatar=SimpleNamespace(url="https://cdn/x.png"))
    assert wp.bot_look(SimpleNamespace(guild=SimpleNamespace(me=me))) == ("Vinted Sniper", "https://cdn/x.png")
    assert wp.bot_look(SimpleNamespace()) == (None, None)


def test_missing_permission_falls_back(monkeypatch):
    class Chan(discord.TextChannel):
        def __init__(self): self.id = 7
        async def webhooks(self): raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "nope")

    pool = wp.WebhookPool()
    assert asyncio.run(pool.hooks_for(Chan(), 1, 2)) == []
    assert asyncio.run(pool.hooks_for(Chan(), 1, 2)) == []      # merkt sich den Fehler (keine Dauerversuche)


def test_parallel_first_sends_create_only_needed_hooks():
    created = []

    class Hook:
        def __init__(self, n): self.user = SimpleNamespace(id=1); self.token = "t"; self.name = wp.WEBHOOK_NAME; self.n = n

    class Chan(discord.TextChannel):
        def __init__(self): self.id = 8
        async def webhooks(self):
            await asyncio.sleep(0.01)
            return list(created)
        async def create_webhook(self, name, reason=None):
            await asyncio.sleep(0.01)
            h = Hook(len(created)); created.append(h); return h

    pool = wp.WebhookPool()

    async def run():
        ch = Chan()
        await asyncio.gather(*(pool.hooks_for(ch, 1, 2) for _ in range(8)))
        return await pool.hooks_for(ch, 1, 2)
    assert len(asyncio.run(run())) == 2 and len(created) == 2


def test_first_send_does_not_wait_for_webhook_creation():
    created = []

    class Hook:
        def __init__(self): self.user = SimpleNamespace(id=1); self.token = "t"; self.name = wp.WEBHOOK_NAME

    class Chan(discord.TextChannel):
        def __init__(self): self.id = 9
        async def webhooks(self): return list(created)
        async def create_webhook(self, name, reason=None):
            await asyncio.sleep(0.05); h = Hook(); created.append(h); return h

    pool = wp.WebhookPool()

    async def run():
        ch = Chan()
        first = await pool.hooks_for(ch, 1, 2, wait=False)     # sofort, Bot sendet
        assert first == [] and not pool.is_known(9, 2)
        await asyncio.sleep(0.3)                                # Hintergrund hat sie angelegt
        return await pool.hooks_for(ch, 1, 2, wait=False)
    assert len(asyncio.run(run())) == 2 and len(created) == 2


def test_first_send_waits_briefly_for_existing_webhooks():
    class Hook:
        def __init__(self): self.user = SimpleNamespace(id=1); self.token = "t"; self.name = wp.WEBHOOK_NAME

    existing = [Hook(), Hook()]

    class Chan(discord.TextChannel):
        def __init__(self): self.id = 10
        async def webhooks(self):
            await asyncio.sleep(0.05)       # vorhandene Webhooks lesen geht schnell
            return list(existing)

    pool = wp.WebhookPool()

    async def run():
        ch = Chan()
        first, second = await asyncio.gather(pool.hooks_for(ch, 1, 2, wait=False, wait_max=0.6),
                                             pool.hooks_for(ch, 1, 2, wait=False, wait_max=0.6))
        return first, second
    first, second = asyncio.run(run())
    assert len(first) == 2 and len(second) == 2   # schon der erste Schub nutzt beide Webhooks
