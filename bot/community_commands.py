"""
Community slash commands - every Discord user manages their OWN things. Few commands, the rest
lives in menus (bot/menus.py), user wish 22.11.2026:

  /help                - tutorial (one page per topic)
  /setup, /konto       - in bot/client.py: accounts menu, switch active account
  /einstellungen       - one big menu: notifications on/off, own hit channel, blocked sellers, -> setup
  /filter_neu          - own search filter from a Vinted search link
  /filter_liste        - own filters; select one -> pause / edit / delete
  /gewinn              - sales minus purchases: this month, last month, this year
  /relist link         - delete OWN item and upload it again (active /setup account)
  /verkaeufer_sperren  - block sellers for your own filters (admins: also for ALL); unblock in /einstellungen;
                         button 🚫 under each hit does the same

The bot owner (Discord user that gets the Account-Manager notifications) additionally
sees the dashboard's own accounts in /gewinn, and their switch also controls those notifications.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import discord
from discord import app_commands

from bot import community as cm
from bot import private_channels as pc
from bot.help import HelpView, page_embed

logger = logging.getLogger("bot.community")

TZ = ZoneInfo("Europe/Berlin")
COLOR = discord.Color.from_rgb(20, 160, 133)


async def _is_allowed(user_id) -> bool:
    from bot.client import _is_allowed as allowed

    return await allowed(user_id)


async def is_owner(bot, user_id) -> bool:
    watcher = getattr(bot, "account_watcher", None)
    if watcher is None:
        return False
    try:
        return str(user_id) == await watcher._target_user(await watcher.get_settings())
    except Exception:
        return False


def _filter_line(sf, dm_ids: set[str], private_id: str = "", number: int = 0) -> str:
    state = "▶️ aktiv" if sf.is_active else "⏸️ pausiert"
    price = f" · bis {sf.price_max:.0f} €" if sf.price_max else ""
    if sf.discord_channel_id in dm_ids:
        where = "Privatnachricht"
    elif private_id and sf.discord_channel_id == private_id:
        where = f"🔒 <#{sf.discord_channel_id}>"
    else:
        where = f"<#{sf.discord_channel_id}>"
    return f"**{number or sf.id}. {sf.name}** - {state}{price} · {sf.total_matches} Treffer · → {where}"


def register(bot) -> None:
    tree = bot.tree

    # -- /help -----------------------------------------------------------------------
    @tree.command(name="help", description="Kleines Tutorial: so nutzt du den Bot")
    async def help_cmd(interaction: discord.Interaction) -> None:
        from bot.permissions import is_admin

        admin = await is_admin(bot, interaction)
        await interaction.response.send_message(embed=page_embed("start"), view=HelpView("start", admin), ephemeral=True)

    # -- /einstellungen: one big menu (bot/menus.py) -----------------------------------
    @tree.command(name="einstellungen", description="Alles an einem Ort: Meldungen an/aus, Filter, Kanal, Sperrliste")
    async def einstellungen_cmd(interaction: discord.Interaction) -> None:
        from bot.menus import SettingsView, settings_embed

        await interaction.response.send_message(embed=await settings_embed(bot, interaction.user),
                                                view=SettingsView(bot, interaction.user.id), ephemeral=True)

    # -- own filters -------------------------------------------------------------------
    async def _target_channel(interaction: discord.Interaction, ziel: str) -> tuple[str, str]:
        """Returns (channel_id, text for the answer). Raises ValueError with a German message."""
        if ziel == "kanal" and interaction.guild is not None:
            return str(interaction.channel_id), f"in <#{interaction.channel_id}> (**sehen alle** in diesem Kanal)"
        if ziel == "privat":
            if interaction.guild is not None and isinstance(interaction.user, discord.Member):
                try:
                    channel, _created = await pc.ensure_channel(bot, interaction.guild, interaction.user)
                    return str(channel.id), f"in deinen privaten Kanal {channel.mention} 🔒"
                except pc.PrivateChannelError as exc:
                    logger.warning("Privater Kanal nicht möglich: %s", exc)
            else:
                channel = await pc.existing_channel(bot, interaction.user.id)
                if channel is not None:
                    return str(channel.id), f"in deinen privaten Kanal {channel.mention} 🔒"
        try:
            dm = await interaction.user.create_dm()
        except discord.HTTPException as exc:
            raise ValueError("Ich kann dir keine Privatnachricht schicken - nutze den Befehl auf dem Server.") from exc
        note = "" if ziel == "dm" else " (privater Kanal ging nicht - später `/einstellungen` → 🔒 Mein Treffer-Kanal)"
        return str(dm.id), f"per **Privatnachricht**{note}"

    @tree.command(name="filter_neu", description="Eigenen Filter aus einem Vinted-Such-Link anlegen")
    @app_commands.describe(link="Link deiner Vinted-Suche (https://www.vinted.de/catalog?...)",
                           name="Name für den Filter, z. B. 'Nike Hoodies'",
                           max_preis="Optional: nur Artikel bis zu diesem Preis (€)",
                           ziel="Wohin sollen die Treffer? (Standard: dein privater Kanal)")
    @app_commands.choices(ziel=[app_commands.Choice(name="Mein privater Kanal (nur ich sehe ihn)", value="privat"),
                                app_commands.Choice(name="Privatnachricht an mich", value="dm"),
                                app_commands.Choice(name="Dieser Kanal (sehen alle hier)", value="kanal")])
    async def filter_neu_cmd(interaction: discord.Interaction, link: str, name: str,
                             max_preis: app_commands.Range[float, 1, 100000] | None = None,
                             ziel: app_commands.Choice[str] | None = None) -> None:
        uid = interaction.user.id
        if not await _is_allowed(uid):
            await interaction.response.send_message("⛔ Du bist für den Bot nicht freigeschaltet.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            channel_id, where = await _target_channel(interaction, ziel.value if ziel else "privat")
            sf = await cm.create_own_filter(uid, name=name, source_url=link, channel_id=channel_id,
                                            price_max=max_preis, unlimited=await is_owner(bot, uid))
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}", ephemeral=True)
            return
        if bot.poller is not None:
            await bot.poller.start_filter(sf.id)
        await interaction.followup.send(
            f"✅ Filter **{await cm.filter_number(uid, sf.id)}. {sf.name}** läuft! Neue Treffer kommen ab jetzt {where}.\n"
            "Anhalten, bearbeiten, löschen: `/filter_liste`", ephemeral=True)

    @tree.command(name="filter_liste", description="Deine Filter: anzeigen, anhalten, bearbeiten, löschen")
    async def filter_liste_cmd(interaction: discord.Interaction) -> None:
        from bot.menus import FilterListView

        filters = await cm.own_filters(interaction.user.id)
        if not filters:
            await interaction.response.send_message("Du hast noch keinen Filter. Leg einen an mit `/filter_neu` (Hilfe: `/help`).",
                                                    ephemeral=True)
            return
        dm = await interaction.user.create_dm()
        private = (await cm.get_user_settings(interaction.user.id)).get("private_channel_id") or ""
        await interaction.response.send_message(
            ("🔎 **Deine Filter:**\n" + "\n".join(_filter_line(f, {str(dm.id)}, private, n) for n, f in enumerate(filters, 1)))[:1900]
            + "\n-# Unten einen Filter wählen → anhalten, bearbeiten oder löschen.",
            view=FilterListView(bot, interaction.user.id, filters), ephemeral=True)

    # -- /relist: eigenen Artikel löschen + identisch neu hochladen (eigenes /setup-Konto) ----
    relisting: set[str] = set()

    async def _relist_ready(interaction: discord.Interaction):
        from bot.features import unavailable

        if text := await unavailable("relist"):
            await interaction.response.send_message(text, ephemeral=True)
            return None
        account = await bot.buyer.registry.get(interaction.user.id) if bot.buyer else None
        if account is None:
            await interaction.response.send_message(
                "Du hast noch kein Vinted-Konto verknüpft. Nutze zuerst **/setup** (dauert 1 Minute).", ephemeral=True)
            return None
        if getattr(bot, "account_manager", None) is None:
            await interaction.response.send_message("⏳ Der Bot startet gerade noch, bitte gleich nochmal.", ephemeral=True)
            return None
        return account

    async def _do_relist(interaction: discord.Interaction, account, item_id: int, description: str | None = None) -> None:
        from scraper.managed_accounts import ManagedAccountError

        uid = str(interaction.user.id)
        if uid in relisting:
            await interaction.followup.send("⏳ Bei dir läuft schon ein Neu-Hochladen - bitte kurz warten.", ephemeral=True)
            return
        relisting.add(uid)
        try:
            res = await bot.account_manager.relist_for_discord_user(uid, account, item_id, description)
        except ManagedAccountError as exc:
            msg = str(exc)
            match = re.search(r"Sicherung (d\d+_\d+_\d{8}-\d{6})", msg)
            view = None
            if match:
                view = discord.ui.View(timeout=None)
                view.add_item(discord.ui.Button(label="Aus Sicherung nochmal hochladen", emoji="🔁",
                                                style=discord.ButtonStyle.primary,
                                                custom_id=f"relist_restore:{match.group(1)}"))
                msg = msg.split(" Alles ist gesichert")[0] + "\nFotos und Daten sind gesichert - tippe unten, um es nochmal zu versuchen."
            await interaction.followup.send(f"❌ {msg}", view=view or discord.utils.MISSING, ephemeral=True)
            return
        except Exception as exc:  # Sitzung abgelaufen, Netz ...
            logger.exception("/relist für %s fehlgeschlagen", uid)
            await interaction.followup.send(f"❌ Neu hochladen fehlgeschlagen: {exc}", ephemeral=True)
            return
        finally:
            relisting.discard(uid)
        new_id = res.get("id")
        text = f"✅ **{res.get('title') or 'Artikel'}** ist neu hochgeladen - er steht jetzt wieder ganz oben bei „Neu“."
        if res.get("description"):
            desc = res["description"]
            text += "\n\n📝 **Neue Beschreibung:**\n" + (desc[:1200] + ("…" if len(desc) > 1200 else ""))
        if res.get("suspicious_photos"):
            text += ("\n⚠️ Vinted hat Fotos als verdächtig markiert - schau in den nächsten Minuten, ob der Artikel "
                     "online bleibt.")
        view = discord.ui.View()
        if new_id:
            view.add_item(discord.ui.Button(label="Neuen Artikel öffnen", emoji="🔍", style=discord.ButtonStyle.link,
                                            url=f"https://www.{account.domain}/items/{new_id}"))
        await interaction.followup.send(text, view=view, ephemeral=True)

    class RelistConfirm(discord.ui.View):
        def __init__(self, account, item_id: int, owner_id: int, text_task: "asyncio.Task") -> None:
            super().__init__(timeout=600)
            self.account, self.item_id, self.owner_id, self.text_task = account, item_id, owner_id, text_task

        async def on_timeout(self) -> None:
            self.text_task.cancel()

        async def interaction_check(self, interaction: discord.Interaction) -> bool:
            return interaction.user.id == self.owner_id

        @discord.ui.button(label="Jetzt neu hochladen", emoji="🔁", style=discord.ButtonStyle.success)
        async def go(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
            self.stop()
            await interaction.response.edit_message(
                content="🔁 Läuft … (1) KI schreibt die neue Beschreibung, (2) alter Artikel wird gelöscht, "
                        "(3) nach ca. 30 s werden Fotos + Artikel neu hochgeladen. Insgesamt bis ca. 4 Minuten - "
                        "du bekommst hier Bescheid.", embed=None, view=None)
            try:
                description, _how = await self.text_task
            except Exception:  # noqa: BLE001 - dann formuliert reupload_item selbst (ohne KI-Wartezeit geht's auch)
                description = None
            await _do_relist(interaction, self.account, self.item_id, description)

        @discord.ui.button(label="Abbrechen", style=discord.ButtonStyle.secondary)
        async def cancel(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
            self.stop()
            self.text_task.cancel()
            await interaction.response.edit_message(content="Abgebrochen - nichts wurde geändert.", embed=None, view=None)

    @tree.command(name="relist", description="Eigenen Vinted-Artikel löschen und identisch neu hochladen (wieder oben bei „Neu“)")
    @app_commands.describe(link="Link zu deinem Artikel, z. B. https://www.vinted.de/items/1234567890-…")
    async def relist_cmd(interaction: discord.Interaction, link: str) -> None:
        from scraper.managed_accounts import ManagedAccountError

        match = re.search(r"/items/(\d+)", link) or re.fullmatch(r"\s*(\d{5,})\s*", link)
        if not match:
            await interaction.response.send_message(
                "⚠️ Das ist kein Artikel-Link. Öffne deinen Artikel auf Vinted → Teilen → Link kopieren.", ephemeral=True)
            return
        account = await _relist_ready(interaction)
        if account is None:
            return
        item_id = int(match.group(1))
        await interaction.response.defer(ephemeral=True, thinking=True)
        key = f"d{interaction.user.id}"
        bot.account_manager._external[key] = account
        try:
            snap = await bot.account_manager.item_snapshot(key, item_id, own_only=True)
        except ManagedAccountError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return
        except Exception as exc:
            await interaction.followup.send(f"❌ Artikel nicht lesbar: {exc}", ephemeral=True)
            return
        f = snap["form"]
        problems = bot.account_manager._missing_fields(snap)
        if snap["state"]:
            await interaction.followup.send(f"⚠️ Der Artikel ist {snap['state']} und kann nicht neu hochgeladen werden.",
                                            ephemeral=True)
            return
        if problems:
            await interaction.followup.send("⚠️ Es fehlen Angaben, nichts wurde geändert: " + ", ".join(problems),
                                            ephemeral=True)
            return
        embed = discord.Embed(title=f"🔁 Neu hochladen: {f['title'][:200]}", color=COLOR,
                              description=(f"💰 {f['price']:.2f} € · 📷 {len(snap['photo_urls'])} Fotos"
                                           + (f" · 🏷️ {f['brand_title']}" if f.get("brand_title") else "")))
        if snap["photo_urls"]:
            embed.set_thumbnail(url=snap["photo_urls"][0])
        # Die Bot-KI braucht für die neue Beschreibung 2-3 min (CPU) - sie schreibt im Hintergrund,
        # Bestätigen geht sofort; der Ablauf wartet dann auf den Text (vor dem Löschen!).
        text_task = asyncio.create_task(bot.account_manager.fresh_description(dict(f)))
        new_title = bot.account_manager.fresh_title(f)
        if new_title != f["title"]:
            embed.add_field(name="🏷️ Titel (leicht geändert)", inline=False, value=new_title[:1000])
        embed.add_field(name="📝 Neue Beschreibung", inline=False, value=(
            "Die KI formuliert sie gerade um (gleiche Fakten, ca. 2–3 Minuten). Du kannst schon bestätigen - "
            "der alte Artikel wird erst gelöscht, wenn der neue Text fertig ist. Sobald er fertig ist, erscheint er hier."))
        embed.add_field(name="Warum?", inline=False, value=(
            "Mit exakt gleicher Beschreibung löscht Vinted den neuen Artikel als „doppeltes Angebot“. "
            "Alle Zahlen, Maße, Marke und Hashtags bleiben erhalten."))
        embed.add_field(name="Was passiert", inline=False, value=(
            "1. Fotos und Angaben werden gesichert\n2. Der alte Artikel wird **gelöscht** (Favoriten/Likes gehen verloren)\n"
            "3. Nach ca. 30 s wird er identisch neu eingestellt → wieder ganz oben bei „Neu“"))
        view = RelistConfirm(account, item_id, interaction.user.id, text_task)
        msg = await interaction.followup.send(embed=embed, view=view, ephemeral=True, wait=True)

        async def _show_text_when_ready() -> None:
            # Sobald die KI fertig ist: Vorschau-Feld mit dem neuen Text füllen (solange noch nicht bestätigt).
            try:
                description, how = await text_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                return
            if view.is_finished() or not description:
                return
            label = {"ki": "von der KI umformuliert", "umgestellt": "umgestellt (ohne KI)"}.get(how, "")
            shown = description[:1000] + ("…" if len(description) > 1000 else "")
            for idx, field in enumerate(embed.fields):
                if field.name == "📝 Neue Beschreibung":
                    embed.set_field_at(idx, name="📝 Neue Beschreibung" + (f" ({label})" if label else ""),
                                       value=shown, inline=False)
            try:
                await msg.edit(embed=embed, view=view)
            except discord.HTTPException:
                logger.debug("/relist-Vorschau ließ sich nicht aktualisieren", exc_info=True)

        asyncio.create_task(_show_text_when_ready())

    async def handle_relist_restore(interaction: discord.Interaction, backup_id: str) -> None:
        if not backup_id.startswith(f"d{interaction.user.id}_"):
            await interaction.response.send_message("⛔ Das ist nicht deine Sicherung.", ephemeral=True)
            return
        account = await _relist_ready(interaction)
        if account is None:
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            res = await bot.account_manager.restore_for_discord_user(interaction.user.id, account, backup_id)
        except Exception as exc:
            await interaction.followup.send(f"❌ Wieder fehlgeschlagen: {exc}", ephemeral=True)
            return
        await interaction.followup.send(f"✅ **{res.get('title') or 'Artikel'}** ist wieder online.", ephemeral=True)

    bot.handle_relist_restore = handle_relist_restore

    # -- Verkäufer sperren (scraper/seller_blocks.py) ----------------------------------
    _SCOPE = [app_commands.Choice(name="Nur meine Filter", value="ich"),
              app_commands.Choice(name="Alle Filter (nur Admins)", value="alle")]

    async def _scope(interaction: discord.Interaction, wo: app_commands.Choice[str] | None) -> str | None:
        """'' = für alle (nur Admin), sonst eigene Discord-ID. None = keine Berechtigung (schon geantwortet)."""
        from bot.permissions import require_admin
        from scraper import seller_blocks

        if wo is not None and wo.value == "alle":
            return seller_blocks.GLOBAL if await require_admin(bot, interaction) else None
        return str(interaction.user.id)

    @tree.command(name="verkaeufer_sperren", description="Verkäufer sperren: seine Artikel werden dir nicht mehr gemeldet")
    @app_commands.describe(verkaeufer="Profil-Link (vinted.de/member/…), Nummer oder Verkäufername",
                           wo="Nur deine Filter (Standard) oder - als Admin - alle Filter")
    @app_commands.choices(wo=_SCOPE)
    async def verkaeufer_sperren_cmd(interaction: discord.Interaction, verkaeufer: str,
                                     wo: app_commands.Choice[str] | None = None) -> None:
        from scraper import seller_blocks

        scope = await _scope(interaction, wo)
        if scope is None:
            return
        found = await seller_blocks.resolve_seller(verkaeufer)
        if found is None:
            await interaction.response.send_message(
                "⚠️ Diesen Verkäufer kenne ich nicht. Nimm den **Profil-Link** (Vinted → Profil → Teilen) "
                "oder den Knopf **🚫 Verkäufer sperren** unter einem Treffer.", ephemeral=True)
            return
        seller_id, login = found
        new = await seller_blocks.block(seller_id, login, scope, str(interaction.user.id))
        where = "für **alle Filter**" if scope == seller_blocks.GLOBAL else "in **deinen Filtern**"
        name = f"**{login}**" if login else f"Verkäufer {seller_id}"
        await interaction.response.send_message(
            f"🚫 {name} ist jetzt {where} gesperrt." if new else f"ℹ️ {name} war {where} schon gesperrt.",
            ephemeral=True)
        if scope != seller_blocks.GLOBAL and not await cm.own_filters(interaction.user.id):
            await interaction.followup.send(
                "-# Hinweis: Persönliche Sperren gelten für deine eigenen Filter (`/filter_neu`). "
                "Treffer in gemeinsamen Kanälen sperrt ein Admin.", ephemeral=True)

    # -- /gewinn -----------------------------------------------------------------------
    async def _account_choices(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        out = [app_commands.Choice(name="Mein aktives Konto (/konto)", value="mein")]
        if bot.buyer is not None:
            mine = await bot.buyer.registry.accounts(interaction.user.id)
            if len(mine) > 1:
                out += [app_commands.Choice(name=f"Mein Konto: {a.get('login')} ({a.get('domain')})"[:100],
                                            value=f"k:{a['key']}") for a in mine]
        if bot.account_manager is not None and await is_owner(bot, interaction.user.id):
            for a in await bot.account_manager.list():
                if a.get("linked"):
                    out.append(app_commands.Choice(name=f"Account Manager: {a.get('label') or a.get('login')}"[:100],
                                                   value=f"m:{a['id']}"))
        cur = (current or "").lower()
        return [c for c in out if cur in c.name.lower()][:25]

    @tree.command(name="gewinn", description="Gewinn deines Vinted-Kontos: Verkäufe minus Einkäufe (Monat, Vormonat, Jahr)")
    @app_commands.describe(konto="Welches Konto? (Standard: dein verknüpftes)")
    @app_commands.autocomplete(konto=_account_choices)
    async def gewinn_cmd(interaction: discord.Interaction, konto: str | None = None) -> None:
        from bot.features import mark_broken, mark_ok, unavailable

        uid = interaction.user.id
        if text := await unavailable("gewinn"):
            await interaction.response.send_message(text, ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        owner = await is_owner(bot, uid)
        view, aid, label = None, 0, ""
        if konto and konto.startswith("m:") and owner and bot.account_manager is not None:
            aid = int(konto[2:]) if konto[2:].isdigit() else 0
            accs = {a["id"]: a for a in await bot.account_manager.list()}
            if aid in accs:
                view, label = bot.account_manager, accs[aid].get("label") or accs[aid].get("login") or f"Konto {aid}"
        if view is None:
            account = None
            if konto and konto.startswith("k:") and bot.buyer is not None:
                from scraper.account import base_user_id

                if base_user_id(konto[2:]) == str(uid):        # only own accounts
                    account = await bot.buyer.registry.get_key(konto[2:])
            if account is None:
                account = await bot.buyer.registry.get(uid) if bot.buyer else None
            if account is not None and bot.account_manager is not None:
                from scraper.user_accounts import view_for

                view, aid, label = view_for(bot.account_manager, account), 0, account.status().get("login") or "Dein Konto"
            elif owner and bot.account_manager is not None:          # owner without /setup: first dashboard account
                first = next((a for a in await bot.account_manager.list() if a.get("linked")), None)
                if first:
                    view, aid, label = bot.account_manager, first["id"], first.get("label") or first.get("login")
        if view is None:
            await interaction.followup.send("Kein Vinted-Konto verknüpft - nutze erst **/setup** (Hilfe: `/help`).",
                                            ephemeral=True)
            return
        now = datetime.now(TZ)
        since = min(start for start, _end in cm.period_starts(now).values())
        try:
            sold = await cm.collect_orders(view, aid, "sold", since)
            bought = await cm.collect_orders(view, aid, "purchased", since)
        except Exception as exc:
            logger.warning("/gewinn: Bestellungen nicht geladen: %s", exc)
            if getattr(exc, "status", None) in (404, 405):
                # Vinted hat die Adresse der Bestellungen geändert (seit 23.11.2026) -> gilt für ALLE Konten
                mark_broken("gewinn", "Vinted hat die Bestellungs-Seite geändert", minutes=30)
                await interaction.followup.send(await unavailable("gewinn") or "⏳ /gewinn ist vorübergehend nicht verfügbar.",
                                                ephemeral=True)
            else:
                await interaction.followup.send(f"❌ Vinted-Bestellungen konnten nicht geladen werden: {exc}",
                                                ephemeral=True)
            return
        mark_ok("gewinn")
        embed = discord.Embed(title=f"💰 Gewinn · {label}", color=COLOR)
        for r in cm.summarize_profit(sold, bought, now):
            sign = "📈" if r.profit >= 0 else "📉"
            value = (f"Verkauft: **{cm.money(r.sold_sum)}** ({r.sold_n}×)\n"
                     f"Gekauft: **{cm.money(r.bought_sum)}** ({r.bought_n}×)\n"
                     f"{sign} Gewinn: **{cm.money(r.profit)}**")
            if r.skipped:
                value += f"\n-# {r.skipped} storniert/erstattet, nicht gezählt"
            if r.currencies - {"EUR"}:
                value += f"\n-# ⚠️ auch andere Währungen: {', '.join(sorted(r.currencies - {'EUR'}))}"
            embed.add_field(name=r.label, value=value, inline=False)
        embed.set_footer(text="Preise laut Vinted-Bestellungen. Versand, den du selbst zahlst, und Kosten außerhalb "
                              "von Vinted sind nicht drin - ein Richtwert.")
        await interaction.followup.send(embed=embed, ephemeral=True)
