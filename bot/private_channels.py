"""
Private filter channels: every community member gets their OWN text channel on
the Discord server (category "🔒 Meine Filter"). Only that person and the bot can
see it (plus server admins - Discord always lets them see everything). Their
filter hits land there instead of in private messages.

The channel id is stored in the personal settings (discord_user_settings,
key private_channel_id). Needs the bot permission "Kanäle verwalten".
"""

from __future__ import annotations

import logging
import re

import discord

from bot import community as cm

logger = logging.getLogger("bot.private_channels")

CATEGORY_NAME = "🔒 Meine Filter"
MAX_PER_CATEGORY = 50            # Discord limit
COLOR = discord.Color.from_rgb(20, 160, 133)


class PrivateChannelError(RuntimeError):
    pass


def channel_name(member: discord.abc.User) -> str:
    """'Max Müller_99' -> 'treffer-max-muller_99' (Discord channel name rules)."""
    raw = (getattr(member, "name", "") or str(member.id)).lower()
    raw = raw.translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}))
    slug = re.sub(r"[^a-z0-9_-]+", "-", raw).strip("-")[:80] or str(member.id)
    return f"treffer-{slug}"


def _overwrites(guild: discord.Guild, member: discord.abc.Snowflake) -> dict:
    return {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        member: discord.PermissionOverwrite(
            view_channel=True, read_message_history=True, send_messages=True,
            use_application_commands=True, manage_messages=True, add_reactions=True),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, embed_links=True, attach_files=True,
            read_message_history=True, manage_messages=True, manage_channels=True,
            # Webhooks für schnellen Versand (bot/webhook_pool.py) - nur setzen, wenn der Bot das Recht hat,
            # sonst würde Discord das Anlegen des Kanals verweigern
            **({"manage_webhooks": True} if getattr(getattr(guild.me, "guild_permissions", None),
                                                     "manage_webhooks", False) else {})),
    }


async def _category(guild: discord.Guild) -> discord.CategoryChannel:
    """First 'Meine Filter' category with free room; creates one (hidden for everyone) if needed."""
    cats = [c for c in guild.categories if c.name.startswith(CATEGORY_NAME)]
    for cat in cats:
        if len(cat.channels) < MAX_PER_CATEGORY:
            return cat
    name = CATEGORY_NAME if not cats else f"{CATEGORY_NAME} {len(cats) + 1}"
    return await guild.create_category(
        name, overwrites={guild.default_role: discord.PermissionOverwrite(view_channel=False),
                          guild.me: discord.PermissionOverwrite(view_channel=True, manage_channels=True)},
        reason="Private Filter-Kanäle der Community")


async def existing_channel(bot, discord_user_id: int | str) -> discord.TextChannel | None:
    settings = await cm.get_user_settings(discord_user_id)
    cid = settings.get("private_channel_id")
    if not cid:
        return None
    channel = bot.get_channel(int(cid))
    if channel is None:
        try:
            channel = await bot.fetch_channel(int(cid))
        except (discord.NotFound, discord.Forbidden):
            return None
        except discord.HTTPException:
            return None
    return channel if isinstance(channel, discord.TextChannel) else None


def welcome_embed(member: discord.abc.User) -> discord.Embed:
    embed = discord.Embed(
        title=f"🔒 Dein privater Treffer-Kanal, {member.display_name}",
        description=(
            "Hier landen **nur deine** Filter-Treffer. Andere Mitglieder sehen diesen Kanal nicht.\n\n"
            "**Knöpfe unter jedem Treffer**\n"
            "🚀 Autobuy - Kauf auf deinem Konto vorbereiten, **du bestätigst die Zahlung selbst**\n"
            "💸 Angebot - x % günstiger anfragen\n"
            "❤️ Favorit - auf deinem Vinted-Konto merken\n\n"
            "**Befehle** (gehen auch direkt hier)\n"
            "`/filter_neu` (neuer Filter) · `/filter_liste` (anhalten, bearbeiten, löschen)\n"
            "`/setup` (Vinted-Konto) · `/einstellungen` · `/help`"),
        color=COLOR)
    embed.set_footer(text="Alte Treffer kannst du hier selbst löschen. Kanal weg? /einstellungen → Mein Treffer-Kanal.")
    return embed


async def ensure_channel(bot, guild: discord.Guild, member: discord.Member) -> tuple[discord.TextChannel, bool]:
    """Returns (channel, created). Re-uses the stored channel, otherwise creates it."""
    channel = await existing_channel(bot, member.id)
    if channel is not None and channel.guild.id == guild.id:
        # make sure the rights are still right (e.g. someone changed them by hand)
        ow = channel.overwrites_for(guild.default_role)
        if ow.view_channel is not False:
            try:
                await channel.set_permissions(guild.default_role, view_channel=False, reason="Privater Kanal")
            except discord.HTTPException:
                pass
        return channel, False
    me = guild.me
    if me is None or not me.guild_permissions.manage_channels:
        raise PrivateChannelError("Dem Bot fehlt auf diesem Server das Recht **Kanäle verwalten** - "
                                  "bitte einen Admin, es dem Bot zu geben.")
    try:
        category = await _category(guild)
        channel = await guild.create_text_channel(
            channel_name(member), category=category, overwrites=_overwrites(guild, member),
            topic=f"Private Vinted-Treffer von {member.display_name} - nur du siehst diesen Kanal.",
            reason=f"Privater Filter-Kanal für {member}")
    except discord.Forbidden as exc:
        raise PrivateChannelError("Discord hat das Anlegen des Kanals verweigert (Rechte des Bots prüfen).") from exc
    await cm.update_user_settings(member.id, str(member), private_channel_id=str(channel.id),
                                  private_guild_id=str(guild.id))
    try:
        msg = await channel.send(content=member.mention, embed=welcome_embed(member))
        await msg.pin()
    except discord.HTTPException:
        pass
    logger.info("Privater Filter-Kanal %s für %s angelegt", channel.id, member)
    return channel, True


async def move_filters_to(discord_user_id: int | str, channel_id: str, from_ids: set[str] | None = None) -> int:
    """Points the user's filters at the private channel. from_ids: only filters currently sending there
    (e.g. the DM channel); None = all own filters."""
    from database.models import SearchFilter
    from database.session import session_scope

    moved = 0
    for sf in await cm.own_filters(discord_user_id):
        if sf.discord_channel_id == channel_id:
            continue
        if from_ids is not None and sf.discord_channel_id not in from_ids:
            continue
        async with session_scope() as db:
            row = await db.get(SearchFilter, sf.id)
            if row is not None:
                row.discord_channel_id = channel_id
                moved += 1
    return moved
