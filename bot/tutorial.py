"""
Short tutorial in the server's #tutorial channel (any text channel with "tutorial" in its name).

Posted automatically when the bot starts (bot/client.py ``on_ready``) and kept up to date: the message id
and a hash of the text are stored (setting ``tutorial_msg:<guild>`` = "<channel>:<message>:<hash>"), so a
changed text EDITS the old message instead of posting a new one. ``/admin tutorial`` forces it (and uses the
current channel if there is no #tutorial).
"""

from __future__ import annotations

import hashlib
import logging

import discord

from bot.help import COLOR

logger = logging.getLogger("bot.tutorial")

INTRO = (
    "Der Bot meldet neue Vinted-Artikel, **sobald sie online gehen**.\n"
    "Du musst **nichts einrichten**, um loszulegen. Alles Weitere ist freiwillig.")

SECTIONS: list[tuple[str, str]] = [
    ("1️⃣  Treffer ansehen  ·  sofort, ohne Einrichtung", (
        "Schau einfach in die **öffentlichen Treffer-Kanäle** des Servers. "
        "Dort postet der Bot laufend neue Artikel für alle.")),
    ("2️⃣  Eigene Suche  ·  freiwillig", (
        "Du willst nach etwas Bestimmtem suchen?\n"
        "**a)** Auf vinted.de suchen und Filter setzen (Marke, Größe, Preis)\n"
        "**b)** Den Link aus der Adresszeile kopieren\n"
        "**c)** `/filter_neu` eingeben, Link und Namen einfügen\n"
        "Die Treffer kommen dann in deinen **privaten Kanal**, den nur du siehst.\n"
        "Ändern oder löschen: `/filter_liste`")),
    ("3️⃣  Setup  ·  freiwillig", (
        "`/setup` öffnet ein Menü. Du brauchst es nur für Extras:\n"
        "**Vinted-Konto** → für 🚀 Autobuy, ❤️ Favorit und 💸 Angebot\n"
        "Im Menü erklärt ❓ **Anleitung**, wo du den Schlüssel findest.")),
    ("🖱️  Die Knöpfe unter jedem Treffer", (
        "🚀 **Autobuy**: öffnet die Kasse, **du bezahlst selbst**\n"
        "💸 **Angebot**: günstigeren Preis vorschlagen\n"
        "❤️ **Favorit**: auf Vinted merken\n"
        "🚫 **Verkäufer sperren**: siehst du nicht mehr")),
    ("📋  Alle Befehle", (
        "`/filter_neu` `/filter_liste`: eigene Suchen\n"
        "`/setup` `/konto`: Konto & Schlüssel, Konto wechseln\n"
        "`/einstellungen`: Meldungen an/aus, Kanal, Sperrliste\n"
        "`/gewinn` `/relist` `/verkaeufer_sperren`\n"
        "`/help`: ausführliche Hilfe zu jedem Thema")),
]


def tutorial_embed() -> discord.Embed:
    embed = discord.Embed(title="📘 So funktioniert der Bot", description=INTRO, color=COLOR)
    for name, value in SECTIONS:
        embed.add_field(name=name, value=value, inline=False)
    embed.set_footer(text="Antworten des Bots auf deine Befehle siehst nur du. Fragen? Schreib einem Admin.")
    return embed


def _hash() -> str:
    return hashlib.sha1(repr((INTRO, SECTIONS)).encode()).hexdigest()[:10]


def find_channel(guild: discord.Guild) -> discord.TextChannel | None:
    me = guild.me
    for ch in guild.text_channels:
        if "tutorial" in ch.name.lower() and (me is None or ch.permissions_for(me).send_messages):
            return ch
    return None


async def post_tutorial(bot, guild: discord.Guild | None, *, fallback=None, force: bool = False):
    """Posts or updates the tutorial. Returns the channel, None if there is nothing to do / no channel."""
    from config.runtime import get_override, set_override

    if guild is None:
        raise RuntimeError("Nur auf einem Server möglich")
    channel = find_channel(guild)
    if channel is None:
        if not force or fallback is None:
            return None
        channel = fallback
    key = f"tutorial_msg:{guild.id}"
    saved = ((await get_override(key)) or "").split(":")
    digest = _hash()
    embed = tutorial_embed()
    if len(saved) == 3 and saved[0] == str(channel.id) and saved[1].isdigit():
        if saved[2] == digest and not force:
            return None                                    # already there and current
        try:
            msg = await channel.fetch_message(int(saved[1]))
            await msg.edit(content=None, embed=embed)
            await set_override(key, f"{channel.id}:{msg.id}:{digest}")
            return channel
        except discord.NotFound:
            pass                                           # deleted -> post a new one
    msg = await channel.send(embed=embed)
    await set_override(key, f"{channel.id}:{msg.id}:{digest}")
    logger.info("Tutorial in #%s (%s) gepostet", channel.name, guild.name)
    return channel


async def post_everywhere(bot) -> None:
    for guild in bot.guilds:
        try:
            await post_tutorial(bot, guild)
        except Exception as exc:
            logger.warning("Tutorial auf Server %s nicht gepostet: %s", guild.id, exc)
