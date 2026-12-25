"""Who may change things that affect EVERYONE on the server (feature switches, tutorial, global seller blocks)?

Allowed: server owner, members with the Discord permission "Administrator" / "Server verwalten",
members with a role whose name contains "admin" or "owner" (e.g. "Admin", "Owner", "Server-Admin"),
and the bot owner (Discord user that gets the Account-Manager notifications).
Personal things (own filters, own account, /gewinn ...) stay open for everyone.
"""

from __future__ import annotations

import discord

ADMIN_ROLE_WORDS = ("admin", "owner")
DENIED_TEXT = "⛔ Das dürfen nur **Admins** oder der **Owner** (Rolle „Admin“/„Owner“). Deine eigenen Sachen kannst du mit `/help` einstellen."


def has_admin_role(member) -> bool:
    """Pure check on a discord.Member (or something that looks like one)."""
    guild = getattr(member, "guild", None)
    if guild is not None and getattr(guild, "owner_id", None) == getattr(member, "id", None):
        return True
    perms = getattr(member, "guild_permissions", None)
    if perms is not None and (perms.administrator or perms.manage_guild):
        return True
    for role in getattr(member, "roles", None) or []:
        name = str(getattr(role, "name", "")).lower()
        if any(w in name for w in ADMIN_ROLE_WORDS):
            return True
    return False


async def is_admin(bot, interaction: discord.Interaction) -> bool:
    from bot.community_commands import is_owner

    if await is_owner(bot, interaction.user.id):
        return True
    return isinstance(interaction.user, discord.Member) and has_admin_role(interaction.user)


async def require_admin(bot, interaction: discord.Interaction) -> bool:
    """True if allowed, otherwise answers with a private 'not allowed' note and returns False."""
    if await is_admin(bot, interaction):
        return True
    if interaction.response.is_done():
        await interaction.followup.send(DENIED_TEXT, ephemeral=True)
    else:
        await interaction.response.send_message(DENIED_TEXT, ephemeral=True)
    return False


async def member_is_admin(bot, user_id) -> bool | None:
    """Live-Prüfung ohne Interaktion (Konto-Portal im Browser): ist dieser Discord-Nutzer auf einem Server des
    Bots Admin? True/False, None = nicht feststellbar (Bot offline, Discord-Fehler)."""
    guilds = list(getattr(bot, "guilds", None) or [])
    if not guilds:
        return None
    uid = int(user_id)
    for guild in guilds:
        member = guild.get_member(uid)
        if member is None:
            try:
                member = await guild.fetch_member(uid)      # ohne Mitglieder-Intent nicht im Speicher
            except discord.NotFound:
                continue
            except discord.HTTPException:
                return None
        if has_admin_role(member):
            return True
    return False
