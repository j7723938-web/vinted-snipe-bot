"""
Menus instead of many slash commands (22.11.2026, user wish: "wenig Befehle, alles in einem großen Menü").

  /setup         -> SetupView: add Vinted accounts (several), pickup points, remove accounts. Not required.
  /konto         -> AccountSwitchView: which account Autobuy, ❤️, 💸, /relist, /gewinn use.
  /einstellungen -> SettingsView: notifications on/off, own channel, blocked sellers, link to /setup.
  /filter_liste  -> FilterListView: pick a filter -> pause / edit / delete.

All answers are ephemeral (only the clicking user sees them); every view checks the user.
"""

from __future__ import annotations

import logging

import discord

from bot import community as cm
from bot import private_channels as pc
from scraper.account import MAX_ACCOUNTS_PER_USER, VintedApiError, VintedAuthError

logger = logging.getLogger("bot.menus")

COLOR = discord.Color.from_rgb(20, 160, 133)
TOKEN_HELP = (
    "**So holst du den Vinted-Schlüssel (`refresh_token_web`):**\n"
    "1. vinted.de in einem **privaten Browserfenster** öffnen und einloggen\n"
    "2. **F12** → Reiter **Anwendung** (Chrome) bzw. **Speicher** (Firefox) → **Cookies** → vinted.de\n"
    "3. Wert von `refresh_token_web` kopieren → in **/setup → Vinted-Konto hinzufügen** einfügen\n"
    "4. Fenster **ohne Ausloggen** schließen (sonst wird die Sitzung ungültig)")


def _uid(interaction: discord.Interaction) -> str:
    return str(interaction.user.id)


class _OwnView(discord.ui.View):
    """View that only its owner may use."""

    def __init__(self, owner_id: int | str, timeout: float = 900) -> None:
        super().__init__(timeout=timeout)
        self.owner_id = str(owner_id)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if _uid(interaction) != self.owner_id:
            await interaction.response.send_message("Das ist nicht dein Menü - öffne dein eigenes mit dem Befehl.",
                                                    ephemeral=True)
            return False
        return True


def _account_label(a: dict) -> str:
    return f"{a.get('login') or 'Konto'} ({a.get('domain') or 'vinted.de'})"


# ==========================================================================
# /setup
# ==========================================================================

async def setup_embed(bot, user: discord.abc.User) -> discord.Embed:
    uid = str(user.id)
    registry = bot.buyer.registry if bot.buyer else None
    accounts = await registry.accounts(uid) if registry else []
    embed = discord.Embed(title="🛠️ Setup", color=COLOR, description=(
        "Hier richtest du alles ein. **Nichts davon ist Pflicht**:\n"
        "• **Vinted-Konto** → 🚀 Autobuy, ❤️ Favorit, 💸 Angebot, /relist, /gewinn, Nachrichten-Meldungen\n"
        "Filter (`/filter_neu`) gehen auch ganz ohne Setup."))
    if accounts:
        lines = [("✅ " if a["active"] else "▫️ ") + f"**{_account_label(a)}**"
                 + (" ← aktiv" if a["active"] and len(accounts) > 1 else "")
                 + (f"\n  ⚠️ {a['last_error']}"[:200] if a.get("last_error") else "") for a in accounts]
        value = "\n".join(lines)
        if len(accounts) > 1:
            value += "\n-# Wechseln: `/konto` oder unten im Auswahlfeld"
    else:
        value = "noch keins → **➕ Vinted-Konto hinzufügen**"
    embed.add_field(name=f"🔑 Vinted-Konten ({len(accounts)}/{MAX_ACCOUNTS_PER_USER})", value=value, inline=False)
    if registry and accounts:
        points = await registry.pickup_points(uid)
        embed.add_field(name="📍 Abholstellen", inline=False, value="\n".join(
            f"{c}: {p.get('label') or p.get('name')}"[:120] for c, p in sorted(points.items()))
            or "keine → **📍 Abholstelle** (pro Land einmal, es wird nichts gekauft)")
    embed.set_footer(text="Nur du siehst dieses Menü. Schlüssel werden verschlüsselt gespeichert.")
    return embed


class VintedAccountModal(discord.ui.Modal, title="Vinted-Konto hinzufügen"):
    token = discord.ui.TextInput(
        label="refresh_token_web (Cookie-Wert)", style=discord.TextStyle.paragraph,
        placeholder="Wert des Cookies refresh_token_web aus dem Browser einfügen", min_length=20, max_length=4000)
    domain = discord.ui.TextInput(label="Vinted-Seite", default="vinted.de", max_length=30, required=False,
                                  placeholder="vinted.de / vinted.fr / vinted.it ...")

    def __init__(self, bot, new_slot: bool) -> None:
        super().__init__(timeout=600)
        self.bot, self.new_slot = bot, new_slot
        if not new_slot:
            self.title = "Vinted-Konto neu verknüpfen"

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            status = await self.bot.buyer.registry.link(
                interaction.user.id, str(interaction.user), refresh_token=str(self.token.value),
                domain=str(self.domain.value or "vinted.de"), new_slot=self.new_slot)
        except (VintedAuthError, VintedApiError) as exc:
            await interaction.followup.send(f"❌ Verknüpfen fehlgeschlagen: {exc}", ephemeral=True)
            return
        except Exception as exc:
            logger.exception("/setup: Konto verknüpfen fehlgeschlagen")
            await interaction.followup.send(f"❌ Vinted nicht erreichbar: {exc}", ephemeral=True)
            return
        watcher = getattr(self.bot, "account_watcher", None)
        if watcher is not None:
            watcher.reset_user(interaction.user.id)   # no flood of old messages from the new account
        n = len(await self.bot.buyer.registry.accounts(interaction.user.id))
        await interaction.followup.send(
            f"✅ Verknüpft als **{status.get('login')}** ({status.get('domain')})"
            + (" - ist jetzt dein **aktives** Konto." if n > 1 else ".")
            + "\n**Tipp:** Unter /setup einmal **📍 Abholstelle** festlegen, dann setzt 🚀 Autobuy sie automatisch.",
            embed=await setup_embed(self.bot, interaction.user),
            view=await SetupView.build(self.bot, interaction.user.id, user=interaction.user), ephemeral=True)


class PickupLinkModal(discord.ui.Modal, title="Abholstelle festlegen"):
    link = discord.ui.TextInput(label="Link zu einem Artikel aus dem Land", max_length=300,
                                placeholder="https://www.vinted.de/items/1234567890-…")

    def __init__(self, bot) -> None:
        super().__init__(timeout=600)
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.bot._handle_pickup_probe(interaction, str(self.link.value))


class RemoveAccountSelect(discord.ui.Select):
    def __init__(self, bot, accounts: list[dict]) -> None:
        self.bot = bot
        super().__init__(placeholder="Welches Konto entfernen?", options=[
            discord.SelectOption(label=_account_label(a)[:100], value=a["key"], emoji="🗑️") for a in accounts[:25]])

    async def callback(self, interaction: discord.Interaction) -> None:
        from scraper.account import base_user_id

        key = self.values[0]
        if base_user_id(key) != _uid(interaction):
            await interaction.response.send_message("⛔ Nicht dein Konto.", ephemeral=True)
            return
        await self.bot.buyer.registry.unlink(key)
        await interaction.response.edit_message(
            content="✅ Konto getrennt, Schlüssel gelöscht. (Das Menü oben aktualisiert sich beim nächsten /setup.)",
            embed=await setup_embed(self.bot, interaction.user), view=await SetupView.build(self.bot, interaction.user.id, user=interaction.user))


class ActiveAccountSelect(discord.ui.Select):
    def __init__(self, bot, accounts: list[dict], refresh: str = "setup") -> None:
        self.bot, self.refresh = bot, refresh
        super().__init__(placeholder="Aktives Konto wählen (für Autobuy & Co.)", options=[
            discord.SelectOption(label=_account_label(a)[:100], value=a["key"], default=a["active"],
                                 emoji="✅" if a["active"] else "🔑") for a in accounts[:25]])

    async def callback(self, interaction: discord.Interaction) -> None:
        key = self.values[0]
        try:
            await self.bot.buyer.registry.set_active(interaction.user.id, key)
        except VintedAuthError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
        watcher = getattr(self.bot, "account_watcher", None)
        if watcher is not None:
            watcher.reset_user(interaction.user.id)
        accounts = await self.bot.buyer.registry.accounts(interaction.user.id)
        active = next((a for a in accounts if a["active"]), None)
        text = f"🔄 Aktiv ist jetzt **{_account_label(active)}**." if active else "🔄 Gewechselt."
        if self.refresh == "konto":
            await interaction.response.edit_message(content=text, embed=await konto_embed(self.bot, interaction.user),
                                                    view=await AccountSwitchView.build(self.bot, interaction.user.id))
        else:
            await interaction.response.edit_message(content=text, embed=await setup_embed(self.bot, interaction.user),
                                                    view=await SetupView.build(self.bot, interaction.user.id, user=interaction.user))


class SetupView(_OwnView):
    def __init__(self, bot, owner_id: int | str, accounts: list[dict] | None = None) -> None:
        super().__init__(owner_id)
        self.bot = bot
        if accounts and len(accounts) > 1:
            self.add_item(ActiveAccountSelect(bot, accounts))

    @classmethod
    async def build(cls, bot, owner_id: int | str, user: discord.abc.User | None = None) -> "SetupView":
        accounts = await bot.buyer.registry.accounts(owner_id) if bot.buyer else []
        return cls(bot, owner_id, accounts)

    async def _ready(self, interaction: discord.Interaction) -> bool:
        if self.bot.buyer is None:
            await interaction.response.send_message("Backend startet noch, bitte gleich nochmal.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Vinted-Konto hinzufügen", emoji="➕", style=discord.ButtonStyle.success, row=0)
    async def add_account(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        from bot.client import _is_allowed

        if not await self._ready(interaction):
            return
        if not await _is_allowed(interaction.user.id):
            await interaction.response.send_message(
                f"⛔ Für Vinted-Konten bist du noch nicht freigeschaltet. Schick dem Admin deine Discord-ID "
                f"`{interaction.user.id}`.", ephemeral=True)
            return
        accounts = await self.bot.buyer.registry.accounts(interaction.user.id)
        if len(accounts) >= MAX_ACCOUNTS_PER_USER:
            await interaction.response.send_message(
                f"Du hast schon {len(accounts)} Konten (höchstens {MAX_ACCOUNTS_PER_USER}). Entferne erst eins.",
                ephemeral=True)
            return
        await interaction.response.send_modal(VintedAccountModal(self.bot, new_slot=True))

    @discord.ui.button(label="Abholstelle", emoji="📍", style=discord.ButtonStyle.secondary, row=0)
    async def pickup(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        if not await self._ready(interaction):
            return
        if await self.bot.buyer.registry.get(interaction.user.id) is None:
            await interaction.response.send_message("Erst ein Vinted-Konto hinzufügen.", ephemeral=True)
            return
        await interaction.response.send_modal(PickupLinkModal(self.bot))

    @discord.ui.button(label="Konto neu verknüpfen", emoji="♻️", style=discord.ButtonStyle.secondary, row=1)
    async def relink(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        if not await self._ready(interaction):
            return
        if await self.bot.buyer.registry.get(interaction.user.id) is None:
            await interaction.response.send_message("Du hast noch kein Konto - nimm **➕ Vinted-Konto hinzufügen**.",
                                                    ephemeral=True)
            return
        await interaction.response.send_modal(VintedAccountModal(self.bot, new_slot=False))

    @discord.ui.button(label="Konto entfernen", emoji="🗑️", style=discord.ButtonStyle.danger, row=1)
    async def remove(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        if not await self._ready(interaction):
            return
        accounts = await self.bot.buyer.registry.accounts(interaction.user.id)
        if not accounts:
            await interaction.response.send_message("Du hast kein verknüpftes Konto.", ephemeral=True)
            return
        view = _OwnView(interaction.user.id, timeout=300)
        view.add_item(RemoveAccountSelect(self.bot, accounts))
        await interaction.response.send_message("Welches Konto soll getrennt werden?", view=view, ephemeral=True)

    @discord.ui.button(label="Anleitung", emoji="❓", style=discord.ButtonStyle.secondary, row=1)
    async def help(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        await interaction.response.send_message(TOKEN_HELP, ephemeral=True,
                                                suppress_embeds=True)

# ==========================================================================
# /konto - switch the active account
# ==========================================================================

async def konto_embed(bot, user: discord.abc.User) -> discord.Embed:
    accounts = await bot.buyer.registry.accounts(user.id) if bot.buyer else []
    embed = discord.Embed(title="🔑 Deine Vinted-Konten", color=COLOR)
    if not accounts:
        embed.description = "Noch kein Konto verknüpft → **/setup**"
        return embed
    lines = []
    for a in accounts:
        line = ("✅ " if a["active"] else "▫️ ") + f"**{_account_label(a)}**" + (" ← aktiv" if a["active"] else "")
        if a.get("last_refresh_at"):
            line += f"\n  -# Sitzung erneuert <t:{int(a['last_refresh_at'])}:R>"
        if a.get("last_error"):
            line += f"\n  ⚠️ {a['last_error']}"[:200]
        lines.append(line)
    embed.description = ("\n".join(lines) + "\n\nDas **aktive** Konto nutzen 🚀 Autobuy, ❤️ Favorit, 💸 Angebot, "
                         "/relist, /gewinn und die Nachrichten-Meldungen.")
    embed.set_footer(text="Konten hinzufügen/entfernen: /setup")
    return embed


class AccountSwitchView(_OwnView):
    @classmethod
    async def build(cls, bot, owner_id: int | str) -> "AccountSwitchView":
        view = cls(owner_id)
        accounts = await bot.buyer.registry.accounts(owner_id) if bot.buyer else []
        if len(accounts) > 1:
            view.add_item(ActiveAccountSelect(bot, accounts, refresh="konto"))
        return view


# ==========================================================================
# /einstellungen - one big menu
# ==========================================================================

async def settings_embed(bot, user: discord.abc.User) -> discord.Embed:
    from bot.community_commands import _filter_line, is_owner

    uid = user.id
    settings = await cm.get_user_settings(uid)
    filters = await cm.own_filters(uid)
    accounts = await bot.buyer.registry.accounts(uid) if bot.buyer else []
    owner = await is_owner(bot, uid)
    on = lambda v: "✅ an" if v else "❌ aus"  # noqa: E731
    embed = discord.Embed(title=f"⚙️ Einstellungen von {getattr(user, 'display_name', user)}", color=COLOR)
    active = next((a for a in accounts if a["active"]), None)
    embed.add_field(name="🔑 Vinted-Konto", inline=True,
                    value=(f"**{_account_label(active)}**" + (f" (+{len(accounts) - 1})" if len(accounts) > 1 else ""))
                    if active else "keins → /setup")
    private = settings.get("private_channel_id") or ""
    embed.add_field(name="🔒 Treffer-Kanal", inline=True, value=f"<#{private}>" if private else "noch keiner")
    limit = "unbegrenzt" if owner else str(await cm.max_filters())
    dm_ids: set[str] = set()
    try:
        dm_ids = {str((await user.create_dm()).id)}
    except Exception:
        pass
    embed.add_field(name=f"📦 Deine Filter ({len(filters)} / {limit})", inline=False,
                    value="\n".join(_filter_line(f, dm_ids, private) for f in filters)[:1000]
                    or "noch keine → `/filter_neu`")
    notify = [f"💬 Neue Vinted-Nachrichten: {on(settings['messages'])}",
              f"💰 Verkäufe: {on(settings['sold'])}",
              f"📦 Filter-Treffer: {'⏸️ pausiert' if settings['paused_filters'] else '✅ an'}"]
    if owner and bot.account_watcher:
        cfg = await bot.account_watcher.get_settings()
        notify.append(f"🗂️ Account Manager (Dashboard-Konten): {on(cfg['enabled'] and (cfg['messages'] or cfg['sold']))}")
    embed.add_field(name="🔔 Benachrichtigungen (Knöpfe unten)", value="\n".join(notify), inline=False)
    embed.set_footer(text="Nur du siehst dieses Menü · Hilfe: /help")
    return embed


async def toggle_notify(bot, user: discord.abc.User, what: str) -> str:
    """what = messages | sold -> flips it, returns the answer text."""
    from bot.community_commands import is_owner

    uid, name = user.id, str(user)
    settings = await cm.get_user_settings(uid)
    want = not settings[what]
    if want and bot.account_watcher is not None:
        bot.account_watcher.reset_user(uid)      # start fresh: no flood of old messages
    await cm.update_user_settings(uid, name, **{what: want})
    label = "neue Vinted-Nachrichten" if what == "messages" else "Verkäufe"
    lines = [f"{'🔔' if want else '🔕'} Meldungen für **{label}**: **{'an' if want else 'aus'}**"]
    owner = await is_owner(bot, uid)
    if owner and bot.account_watcher is not None:
        cfg = await bot.account_watcher.get_settings()
        cfg[what] = want
        if want:
            cfg["enabled"] = True
        await bot.account_watcher.save_settings(cfg)
        lines.append("🗂️ Gilt auch für die Konten im Account Manager (Dashboard).")
    if want and not owner and (bot.buyer is None or await bot.buyer.registry.get(uid) is None):
        lines.append("⚠️ Noch kein Vinted-Konto verknüpft - erst mit `/setup` kommen Meldungen an.")
    if want:
        lines.append("📬 Kommt per Privatnachricht (Prüfung alle ~2 Minuten). Der Bot liest nur.")
    return "\n".join(lines)


async def toggle_hits(bot, user: discord.abc.User) -> str:
    uid, name = user.id, str(user)
    settings = await cm.get_user_settings(uid)
    filters = await cm.own_filters(uid)
    if not filters:
        return "Du hast noch keine Filter (`/filter_neu`)."
    if not settings["paused_filters"]:
        ids = [f.id for f in filters if f.is_active]
        for fid in ids:
            await cm.set_filter_active(fid, False)
            if bot.poller is not None:
                await bot.poller.stop_filter(fid)
        await cm.update_user_settings(uid, name, paused_filters=sorted(ids) or [0])
        return f"🔕 {len(ids)} Filter angehalten - keine Treffer mehr, bis du wieder drückst."
    own_ids = {f.id for f in filters}
    ids = [i for i in settings["paused_filters"] if i in own_ids] or [f.id for f in filters if not f.is_active]
    for fid in ids:
        await cm.set_filter_active(fid, True)
        if bot.poller is not None:
            await bot.poller.start_filter(fid)
    await cm.update_user_settings(uid, name, paused_filters=[])
    return f"🔔 {len(ids)} Filter laufen wieder."


class SettingsView(_OwnView):
    def __init__(self, bot, owner_id: int | str) -> None:
        super().__init__(owner_id)
        self.bot = bot

    async def _refresh(self, interaction: discord.Interaction, text: str) -> None:
        await interaction.response.edit_message(content=text, embed=await settings_embed(self.bot, interaction.user),
                                                view=SettingsView(self.bot, interaction.user.id))

    @discord.ui.button(label="Nachrichten", emoji="💬", style=discord.ButtonStyle.secondary, row=0)
    async def messages(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        await self._refresh(interaction, await toggle_notify(self.bot, interaction.user, "messages"))

    @discord.ui.button(label="Verkäufe", emoji="💰", style=discord.ButtonStyle.secondary, row=0)
    async def sold(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        await self._refresh(interaction, await toggle_notify(self.bot, interaction.user, "sold"))

    @discord.ui.button(label="Filter-Treffer an/aus", emoji="📦", style=discord.ButtonStyle.secondary, row=0)
    async def hits(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        await self._refresh(interaction, await toggle_hits(self.bot, interaction.user))

    @discord.ui.button(label="Mein Treffer-Kanal", emoji="🔒", style=discord.ButtonStyle.primary, row=1)
    async def channel(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Das geht nur auf dem Discord-Server, nicht in Privatnachrichten.",
                                                    ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            channel, created = await pc.ensure_channel(self.bot, interaction.guild, interaction.user)
        except pc.PrivateChannelError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return
        dm = await interaction.user.create_dm()
        moved = await pc.move_filters_to(interaction.user.id, str(channel.id), from_ids={str(dm.id)})
        text = f"🔒 {'Neu angelegt' if created else 'Dein Kanal'}: {channel.mention} - nur du siehst ihn."
        if moved:
            text += f"\n📦 {moved} Filter schicken ihre Treffer ab jetzt dorthin statt per Privatnachricht."
        await interaction.followup.send(text, ephemeral=True)

    @discord.ui.button(label="Gesperrte Verkäufer", emoji="🚫", style=discord.ButtonStyle.secondary, row=1)
    async def blocks(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        text, view = await blocks_menu(self.bot, interaction)
        await interaction.response.send_message(text, view=view, ephemeral=True, suppress_embeds=True)

    @discord.ui.button(label="Konten & Schlüssel", emoji="🛠️", style=discord.ButtonStyle.success, row=1)
    async def setup(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        await interaction.response.send_message(embed=await setup_embed(self.bot, interaction.user),
                                                view=await SetupView.build(self.bot, interaction.user.id, user=interaction.user),
                                                ephemeral=True)


# -- blocked sellers -------------------------------------------------------------

class UnblockSelect(discord.ui.Select):
    def __init__(self, bot, rows, scope: str, label: str) -> None:
        self.bot, self.scope = bot, scope
        super().__init__(placeholder=label, options=[
            discord.SelectOption(label=(r.seller_login or str(r.seller_id))[:100], value=str(r.seller_id), emoji="↩️")
            for r in rows[:25]])

    async def callback(self, interaction: discord.Interaction) -> None:
        from bot.permissions import require_admin
        from scraper import seller_blocks

        if self.scope == seller_blocks.GLOBAL and not await require_admin(self.bot, interaction):
            return
        scope = self.scope if self.scope == seller_blocks.GLOBAL else _uid(interaction)
        await seller_blocks.unblock(self.values[0], scope)
        text, view = await blocks_menu(self.bot, interaction)
        await interaction.response.edit_message(content="↩️ Freigegeben.\n\n" + text, view=view)


async def blocks_menu(bot, interaction: discord.Interaction) -> tuple[str, discord.ui.View]:
    from bot.permissions import is_admin
    from scraper import seller_blocks

    def lines(rows) -> str:
        return "\n".join(f"• [{r.seller_login or r.seller_id}](https://www.vinted.de/member/{r.seller_id})"
                         for r in rows[:30]) + (f"\n… und {len(rows) - 30} weitere" if len(rows) > 30 else "")

    view = _OwnView(interaction.user.id, timeout=600)
    own = await seller_blocks.list_blocks(_uid(interaction))
    parts = [f"🚫 **Deine Sperrliste** ({len(own)}):\n" + (lines(own) if own else "_leer_")]
    if own:
        view.add_item(UnblockSelect(bot, own, _uid(interaction), "Verkäufer wieder freigeben …"))
    if await is_admin(bot, interaction):
        everyone = await seller_blocks.list_blocks(seller_blocks.GLOBAL)
        parts.append(f"🛡️ **Für alle gesperrt** ({len(everyone)}):\n" + (lines(everyone) if everyone else "_leer_"))
        if everyone:
            view.add_item(UnblockSelect(bot, everyone, seller_blocks.GLOBAL, "Für alle wieder freigeben …"))
    parts.append("-# Sperren: Knopf 🚫 unter einem Treffer oder `/verkaeufer_sperren`")
    return "\n\n".join(parts)[:1990], view


# ==========================================================================
# /filter_liste - pick a filter, then pause / edit / delete
# ==========================================================================

class FilterEditModal(discord.ui.Modal, title="Filter bearbeiten"):
    def __init__(self, bot, sf) -> None:
        super().__init__(timeout=600)
        self.bot, self.filter_id, self.was_active = bot, sf.id, sf.is_active
        self.name = discord.ui.TextInput(label="Name", default=sf.name[:100], max_length=100)
        self.price = discord.ui.TextInput(label="Höchstpreis in € (leer = keine Grenze)", required=False,
                                          max_length=10, default=f"{sf.price_max:.0f}" if sf.price_max else "")
        self.link = discord.ui.TextInput(label="Vinted-Such-Link (leer = unverändert)", required=False,
                                         max_length=2000, style=discord.TextStyle.paragraph)
        for item in (self.name, self.price, self.link):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        sf = await cm.get_own_filter(interaction.user.id, self.filter_id)
        if sf is None:
            await interaction.response.send_message("⚠️ Den Filter gibt es nicht mehr.", ephemeral=True)
            return
        raw_price = str(self.price.value or "").replace("€", "").replace(",", ".").strip()
        try:
            price = float(raw_price) if raw_price else 0.0
        except ValueError:
            await interaction.response.send_message("⚠️ Der Höchstpreis muss eine Zahl sein.", ephemeral=True)
            return
        name = str(self.name.value).strip()
        link = str(self.link.value or "").strip() or None
        try:
            changes = await cm.edit_filter(sf.id, name=name if name and name != sf.name else None,
                                           price_max=price if price != (sf.price_max or 0) else None, source_url=link)
        except ValueError as exc:
            await interaction.response.send_message(f"⚠️ {exc}", ephemeral=True)
            return
        if link and self.bot.poller is not None and sf.is_active:     # new search -> restart the loop
            await self.bot.poller.stop_filter(sf.id)
            await self.bot.poller.start_filter(sf.id)
        await interaction.response.send_message(
            f"✏️ **Filter {await cm.filter_number(interaction.user.id, sf.id)}** geändert: {', '.join(changes)}" if changes else "Nichts geändert.", ephemeral=True)


class FilterActions(_OwnView):
    def __init__(self, bot, owner_id, sf) -> None:
        super().__init__(owner_id, timeout=600)
        self.bot, self.filter_id = bot, sf.id
        self.pause.label = "Anhalten" if sf.is_active else "Starten"
        self.pause.emoji = "⏸️" if sf.is_active else "▶️"

    async def _filter(self, interaction: discord.Interaction):
        sf = await cm.get_own_filter(interaction.user.id, self.filter_id)
        if sf is None:
            await interaction.response.send_message("⚠️ Den Filter gibt es nicht mehr.", ephemeral=True)
        return sf

    @discord.ui.button(label="Anhalten", emoji="⏸️", style=discord.ButtonStyle.secondary)
    async def pause(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        sf = await self._filter(interaction)
        if sf is None:
            return
        active = not sf.is_active
        await cm.set_filter_active(sf.id, active)
        if self.bot.poller is not None:
            await (self.bot.poller.start_filter(sf.id) if active else self.bot.poller.stop_filter(sf.id))
        sf.is_active = active
        await interaction.response.edit_message(
            content=f"{'▶️ Läuft wieder' if active else '⏸️ Angehalten'}: **{await cm.filter_number(interaction.user.id, sf.id)}. {sf.name}**",
            view=FilterActions(self.bot, self.owner_id, sf))

    @discord.ui.button(label="Bearbeiten", emoji="✏️", style=discord.ButtonStyle.primary)
    async def edit(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        sf = await self._filter(interaction)
        if sf is not None:
            await interaction.response.send_modal(FilterEditModal(self.bot, sf))

    @discord.ui.button(label="Löschen", emoji="🗑️", style=discord.ButtonStyle.danger)
    async def delete(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        sf = await self._filter(interaction)
        if sf is None:
            return
        if self.bot.poller is not None:
            await self.bot.poller.stop_filter(sf.id)
        number = await cm.filter_number(interaction.user.id, sf.id)
        await cm.delete_filter(sf.id)
        await interaction.response.edit_message(content=f"🗑️ Filter **{number}. {sf.name}** gelöscht.", view=None)


class FilterSelect(discord.ui.Select):
    def __init__(self, bot, filters) -> None:
        self.bot = bot
        super().__init__(placeholder="Filter wählen → Anhalten / Bearbeiten / Löschen", options=[
            discord.SelectOption(label=f"{n}. {f.name}"[:100], value=str(f.id), emoji="▶️" if f.is_active else "⏸️",
                                 description=(f"bis {f.price_max:.0f} € · " if f.price_max else "")
                                 + f"{f.total_matches} Treffer") for n, f in enumerate(filters[:25], 1)])

    async def callback(self, interaction: discord.Interaction) -> None:
        sf = await cm.get_own_filter(interaction.user.id, int(self.values[0]))
        if sf is None:
            await interaction.response.send_message("⚠️ Den Filter gibt es nicht mehr.", ephemeral=True)
            return
        await interaction.response.send_message(
            f"**{await cm.filter_number(interaction.user.id, sf.id)}. {sf.name}** - {'▶️ aktiv' if sf.is_active else '⏸️ pausiert'}"
            + (f" · bis {sf.price_max:.0f} €" if sf.price_max else "") + f"\n-# {sf.source_url[:300]}",
            view=FilterActions(self.bot, interaction.user.id, sf), ephemeral=True, suppress_embeds=True)


class FilterListView(_OwnView):
    def __init__(self, bot, owner_id, filters) -> None:
        super().__init__(owner_id)
        if filters:
            self.add_item(FilterSelect(bot, filters))
