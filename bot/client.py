"""
The Discord bot. Runs as an asyncio task inside the FastAPI event loop
(see backend/main.py) - one process is lighter on a Raspberry Pi.

Slash commands (synced to every server the bot is in, so they show up immediately).
Few commands, the rest is in menus (bot/menus.py) - user wish 22.11.2026:

  /setup        - menu: add several Vinted accounts (refresh_token_web),
                  pickup points per country (test checkout, nothing is bought), remove accounts.
                  Neither is required.
  /konto        - switch the ACTIVE Vinted account (Autobuy, ❤️, 💸, /relist, /gewinn, notifications)
  /help, /einstellungen, /filter_neu, /filter_liste, /relist, /gewinn, /verkaeufer_sperren
                - community commands, see bot/community_commands.py
  /admin …      - ONE entry for the owner/admins (Discord permission "Administrator"; nobody else sees it):
                  tutorial (posts the tutorial into #tutorial), funktion (switch features), status
  Status under the bot name: "Schaut zu /help".

Buttons on listing alerts are handled generically in ``on_interaction`` via
their ``custom_id`` so they keep working after restarts:
  save_listing:<owner>:<listing>  - old ⭐ button (dashboard bookmark) - now handled like fav_listing
  buy_listing:<listing>           - 🚀 Autobuy: checkout on the clicker's account, pay link right away
  fav_listing:<listing>           - ❤️ favourite on Vinted with the clicker's own account (toggle)
  offer_listing:<listing>         - 💸 form "x % günstiger" -> price offer to the seller (scraper/item_actions.py)
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime

import discord
from discord import app_commands
from sqlalchemy import select

from bot.embeds import build_checkout_dm, flag
from bot.permissions import require_admin
from config.runtime import get_override
from database.models import FavoriteListing, Listing, SearchFilter
from database.session import session_scope
from scraper.account import VintedApiError, VintedAuthError

logger = logging.getLogger("bot.client")

_ITEM_URL_RE = re.compile(r"https?://(?:www\.)?(vinted\.[a-z.]+)/items/(\d+)")


async def _is_allowed(user_id: int | str) -> bool:
    """Empty list in the dashboard = everyone on the server may link their own account."""
    raw = (await get_override("buy_allowed_discord_user_ids")) or ""
    allowed = {x.strip() for x in raw.replace(";", ",").split(",") if x.strip()}
    return not allowed or str(user_id) in allowed


# --------------------------------------------------------------------------
# 💸 offer form (button "Angebot" under a listing alert)
# --------------------------------------------------------------------------

def _vinted_failure_text(feature: str, exc: Exception) -> str:
    """Vinted-Fehler bei ❤️/💸: Adresse weg (404/405), Bot-Schutz (403) oder Vinted-Störung (5xx) = Funktion
    vorübergehend nicht verfügbar (für alle, eine Weile). Sonst (z. B. Artikel verkauft) die echte Meldung."""
    from bot.features import mark_broken, unavailable_text

    status = getattr(exc, "status", None)
    if status in (404, 405) or (isinstance(status, int) and status >= 500):
        mark_broken(feature, f"Vinted antwortet mit Fehler {status}", minutes=30)
        return unavailable_text(feature, f"Vinted antwortet mit Fehler {status}")
    if status == 403:
        mark_broken(feature, "Vinted-Bot-Schutz", minutes=10)
        return unavailable_text(feature, "Vinted-Bot-Schutz")
    return f"❌ {exc}"


class OfferModal(discord.ui.Modal, title="Angebot senden"):
    def __init__(self, account, info: dict) -> None:
        super().__init__(timeout=300)
        self.account, self.info = account, info
        price = float(info["price"])
        self.percent = discord.ui.TextInput(
            label=f"Wie viel % günstiger? (Preis {price:.2f} €)"[:45],
            placeholder="z. B. 10  (oder fester Preis: 45€)", default="10", max_length=12)
        self.add_item(self.percent)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        from scraper.item_actions import parse_offer_input, send_offer

        price = float(self.info["price"])
        try:
            offer = parse_offer_input(str(self.percent.value), price)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await send_offer(self.account, self.info["item_id"], self.info["seller_id"], offer,
                             self.info["currency"])
        except (VintedApiError, VintedAuthError) as exc:
            view = discord.ui.View()
            view.add_item(discord.ui.Button(label="Inserat öffnen", style=discord.ButtonStyle.link,
                                            url=self.info["url"]))
            text = _vinted_failure_text("angebot", exc)
            if text.startswith("❌"):
                text = f"❌ Angebot nicht gesendet: {exc}"
            await interaction.followup.send(text + "\n-# Auf Vinted kannst du selbst ein Angebot machen:",
                                            view=view, ephemeral=True)
            return
        except Exception:
            from bot.features import unavailable_text

            logger.exception("Angebot für Artikel %s fehlgeschlagen", self.info["item_id"])
            await interaction.followup.send(unavailable_text("angebot"), ephemeral=True)
            return
        pct = round((1 - offer / price) * 100)
        await interaction.followup.send(
            f"💸 Angebot über **{offer:.2f} €** ({pct} % unter {price:.2f} €) an den Verkäufer geschickt.\n"
            "-# Die Antwort siehst du in deinen Vinted-Nachrichten.", ephemeral=True)


# --------------------------------------------------------------------------
# Pickup point selection
# --------------------------------------------------------------------------

class PickupSelect(discord.ui.Select):
    def __init__(self, bot: "NotifierBot", owner_id: int, country: str, points: list[dict]) -> None:
        self.bot, self.owner_id, self.country, self.points = bot, owner_id, country, points
        options = []
        for i, p in enumerate(points[:25]):
            desc = p.get("address") or ""
            if isinstance(p.get("distance"), (int, float)):
                d = p["distance"]
                desc = (f"{d / 1000:.1f} km · " if d >= 1000 else f"{int(d)} m · ") + desc
            options.append(discord.SelectOption(label=str(p["name"])[:100], description=desc[:100] or None,
                                                value=str(i)))
        super().__init__(placeholder=f"Abholstelle für {country} wählen", options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Das ist nicht deine Auswahl.", ephemeral=True)
            return
        point = dict(self.points[int(self.values[0])])
        await self.bot.buyer.registry.set_pickup_point(self.owner_id, self.country, point)
        await interaction.response.edit_message(
            content=f"✅ Abholstelle für {flag(self.country)} **{self.country}** gespeichert:\n📍 {point['label']}\n"
                    "Wird ab jetzt bei Autobuy automatisch in der Kasse gesetzt.",
            view=None,
        )


# --------------------------------------------------------------------------
# Bot
# --------------------------------------------------------------------------

class NotifierBot(discord.Client):
    def __init__(self, buyer=None, vinted=None) -> None:
        intents = discord.Intents.default()
        super().__init__(intents=intents,
                         activity=discord.Activity(type=discord.ActivityType.watching, name="/help"))
        self.started_at: datetime | None = None
        self.buyer = buyer    # scraper.buyer.BuyerService | None
        self.vinted = vinted  # scraper.vinted_client.VintedClient | None (anonymous, for item/seller lookups)
        self.poller = None            # set by BotManager (community filters)
        self.account_manager = None   # scraper.managed_accounts.AccountManager
        self.account_watcher = None   # scraper.account_watch.AccountWatcher
        self.tree = app_commands.CommandTree(self)
        self.tree.on_error = self._on_command_error
        from bot.features import install_friendly_errors

        install_friendly_errors()  # Menü-/Formular-Fehler -> „vorübergehend nicht verfügbar“
        self._commands_synced = False
        self._register_commands()

    async def _on_command_error(self, interaction: discord.Interaction, error: Exception) -> None:
        name = (interaction.data or {}).get("name")
        logger.error("Command /%s fehlgeschlagen", name, exc_info=error)
        if isinstance(error, app_commands.CheckFailure):
            text = "⛔ Das darfst du hier nicht."
        elif isinstance(error, app_commands.CommandOnCooldown):
            text = f"⏳ Kurz warten - in {error.retry_after:.0f} s geht es wieder."
        else:
            text = (f"⏳ **/{name}** ist gerade **vorübergehend nicht verfügbar** (unerwarteter Fehler, wurde gemeldet). "
                    f"Bitte später nochmal probieren.\n-# {type(getattr(error, 'original', error)).__name__}")
        from bot.features import answer

        await answer(interaction, text)

    # -- lifecycle -------------------------------------------------------------

    async def on_ready(self) -> None:
        self.started_at = datetime.utcnow()
        logger.info("Discord bot online as %s (%d guild(s))", self.user, len(self.guilds))
        if not self._commands_synced:
            self._commands_synced = True
            for guild in self.guilds:
                try:
                    self.tree.copy_global_to(guild=guild)
                    await self.tree.sync(guild=guild)
                except Exception:
                    logger.exception("Slash-Commands für Server %s nicht synchronisiert", guild.id)
            logger.info("Slash-Commands bereit: %s", ", ".join(sorted("/" + c.name for c in self.tree.get_commands())))
            from bot.tutorial import post_everywhere

            await post_everywhere(self)

    async def on_guild_join(self, guild: discord.Guild) -> None:
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    @property
    def is_online(self) -> bool:
        return self.is_ready() and not self.is_closed()

    @property
    def uptime_seconds(self) -> float:
        if not self.started_at:
            return 0.0
        return (datetime.utcnow() - self.started_at).total_seconds()

    # -- slash commands ----------------------------------------------------------

    def _register_commands(self) -> None:
        bot = self

        @self.tree.command(name="setup",
                           description="Einrichten: Vinted-Konten (Autobuy, ❤️, 💸) und Abholstellen")
        async def setup_cmd(interaction: discord.Interaction) -> None:
            from bot.menus import SetupView, setup_embed

            if bot.buyer is None:
                await interaction.response.send_message("Backend startet noch, bitte gleich nochmal.", ephemeral=True)
                return
            await interaction.response.send_message(embed=await setup_embed(bot, interaction.user),
                                                    view=await SetupView.build(bot, interaction.user.id, user=interaction.user),
                                                    ephemeral=True)

        @self.tree.command(name="konto", description="Vinted-Konto wechseln (für Autobuy, ❤️, 💸, /relist, /gewinn)")
        async def konto_cmd(interaction: discord.Interaction) -> None:
            from bot.menus import AccountSwitchView, konto_embed

            if bot.buyer is None:
                await interaction.response.send_message("Backend startet noch, bitte gleich nochmal.", ephemeral=True)
                return
            accounts = await bot.buyer.registry.accounts(interaction.user.id)
            note = None
            if len(accounts) == 1:
                note = "Du hast nur ein Konto. Weitere hinzufügen: **/setup → ➕ Vinted-Konto hinzufügen**."
            await interaction.response.send_message(note, embed=await konto_embed(bot, interaction.user),
                                                    view=await AccountSwitchView.build(bot, interaction.user.id),
                                                    ephemeral=True)

        # Admin-Befehle: EIN Eintrag "/admin …", nur für Mitglieder mit Administrator-Recht sichtbar
        # (Server-Owner immer). Zusätzlich prüft jeder Befehl require_admin.
        admin = app_commands.Group(name="admin", description="[Owner] Tutorial, Funktionen, Status",
                                   default_permissions=discord.Permissions(administrator=True), guild_only=True)

        @admin.command(name="tutorial", description="Tutorial im Kanal #tutorial neu schreiben (oder in diesem Kanal)")
        async def tutorial_cmd(interaction: discord.Interaction) -> None:
            from bot.tutorial import post_tutorial

            if not await require_admin(bot, interaction):
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                where = await post_tutorial(bot, interaction.guild, fallback=interaction.channel, force=True)
            except Exception as exc:
                logger.exception("Tutorial nicht gepostet")
                await interaction.followup.send(f"❌ Tutorial nicht gepostet: {exc}", ephemeral=True)
                return
            await interaction.followup.send(f"✅ Tutorial steht in {where.mention}.", ephemeral=True)

        from bot.features import FEATURES

        @admin.command(name="funktion", description="Funktion für alle als „vorübergehend nicht verfügbar“ markieren / wieder an")
        @app_commands.describe(funktion="Welche Funktion?", an="An (verfügbar) oder aus (nicht verfügbar)")
        @app_commands.choices(funktion=[app_commands.Choice(name=v, value=k) for k, v in FEATURES.items()])
        async def funktion_cmd(interaction: discord.Interaction, funktion: app_commands.Choice[str], an: bool) -> None:
            from bot.features import mark_ok
            from config.runtime import set_override

            if not await require_admin(bot, interaction):
                return
            await set_override(f"feature_off:{funktion.value}", "0" if an else "1")
            if an:
                mark_ok(funktion.value)
            from bot.availability import forget

            forget()   # 🔄-Knopf: Schalter sofort neu lesen
            await interaction.response.send_message(
                f"✅ **{funktion.name}** ist jetzt für alle verfügbar." if an else
                f"⏳ **{funktion.name}** zeigt jetzt allen „vorübergehend nicht verfügbar“.", ephemeral=True)

        @admin.command(name="status", description="Läuft alles? Funktionen, Artikelseiten (Vinted-Drosselung), Bot")
        async def status_cmd(interaction: discord.Interaction) -> None:
            from bot.features import status_lines

            if not await require_admin(bot, interaction):
                return
            lines = await status_lines()
            gate = getattr(self.vinted, "gate", None)
            if gate is not None:
                g = gate.status()
                lines.append("")
                lines.append("📄 **Artikelseiten**: " + (f"⏳ pausiert, noch {g['pause_left']} s" if g["pause_left"]
                                                       else ("🐢 langsamer (kurz nach Drosselung)" if g["slow"] else "✅ normal"))
                             + f"\n-# seit Start: {g['ok']} geladen · {g['blocked']}× gedrosselt · {g['skipped']} übersprungen")
            lines.append(f"🤖 Discord-Ping: {round(self.latency * 1000)} ms · {len(self.guilds)} Server")
            await interaction.response.send_message("\n".join(lines), ephemeral=True)

        self.tree.add_command(admin)

        from bot.community_commands import register as register_community

        register_community(self)

    async def _handle_pickup_probe(self, interaction: discord.Interaction, link: str) -> None:
        m = _ITEM_URL_RE.search(link or "")
        if not m:
            await interaction.response.send_message("Bitte einen Artikel-Link einfügen (…/items/123456…).",
                                                    ephemeral=True)
            return
        if self.buyer is None or await self.buyer.registry.get(interaction.user.id) is None:
            await interaction.response.send_message("Erst dein Konto mit **/setup** verknüpfen.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        domain, item_id = m.group(1), m.group(2)
        item_url = f"https://www.{domain}/items/{item_id}"
        try:
            details = await self.vinted.item_details(item_url)
            seller_id = details.get("seller_id")
            if not seller_id:
                raise VintedApiError("Verkäufer des Artikels nicht gefunden (Artikel verkauft/gelöscht?)")
            seller = await self.vinted.seller_details(str(seller_id), domain)
            country = (seller.get("seller_country") or "").upper()
            if not country:
                raise VintedApiError("Land des Verkäufers nicht erkannt")
            points, checkout_url = await self.buyer.probe_pickup_points(
                discord_user_id=str(interaction.user.id), vinted_item_id=item_id, seller_id=str(seller_id),
            )
        except (VintedAuthError, VintedApiError) as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return
        except Exception as exc:
            logger.exception("Abholstellen-Test fehlgeschlagen")
            await interaction.followup.send(f"❌ Test-Kasse fehlgeschlagen: {exc}", ephemeral=True)
            return

        if not points:
            view = discord.ui.View()
            view.add_item(discord.ui.Button(label="Test-Kasse öffnen", style=discord.ButtonStyle.link, url=checkout_url))
            await interaction.followup.send(
                f"Die Test-Kasse für {flag(country)} **{country}** wurde geöffnet, aber in Vinteds Antwort habe ich "
                "keine Abholstellen-Liste gefunden. Der Aufbau der Antwort wurde (ohne persönliche Daten) in "
                "`checkout_structure.json` gespeichert, damit die Auswahl angepasst werden kann. Bis dahin wählst "
                "du die Abholstelle beim Bezahlen direkt auf Vinted.",
                view=view, ephemeral=True,
            )
            return
        view = discord.ui.View(timeout=600)
        view.add_item(PickupSelect(self, interaction.user.id, country, points))
        await interaction.followup.send(
            f"📍 Abholstellen in deiner Nähe für Käufe aus {flag(country)} **{country}** "
            f"({len(points)} gefunden, nächste zuerst). Es wurde nichts gekauft.",
            view=view, ephemeral=True,
        )

    # -- buttons -------------------------------------------------------------------

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type == discord.InteractionType.application_command:
            logger.info("Command /%s von %s (%s)", (interaction.data or {}).get("name"), interaction.user,
                        interaction.user.id)
            return
        if interaction.type != discord.InteractionType.component:
            return
        custom_id: str = (interaction.data or {}).get("custom_id", "")
        try:
            await self._dispatch_component(interaction, custom_id)
        except Exception:  # noqa: BLE001 - nie „Interaktion fehlgeschlagen“ für Mitglieder
            from bot.features import GENERIC_ERROR, answer

            logger.exception("Knopf %s fehlgeschlagen", custom_id.split(":", 1)[0])
            await answer(interaction, GENERIC_ERROR)

    async def _dispatch_component(self, interaction: discord.Interaction, custom_id: str) -> None:
        from bot.features import answer, unavailable

        feature = {"buy_listing": "autobuy", "fav_listing": "favorit", "save_listing": "favorit",
                   "offer_listing": "angebot", "relist_restore": "relist",
                   "check_avail": "verfuegbar"}.get(custom_id.split(":", 1)[0])
        if feature and feature != "autobuy" and (text := await unavailable(feature)):
            if not await self._test_phase_ok(feature, interaction):
                await answer(interaction, text)
                return
        if custom_id.startswith("save_listing:"):
            # old "Merken" button (saved into the dashboard) -> now also a Vinted favourite,
            # community members must not write into the admin's dashboard
            await self._handle_fav_listing(interaction, "fav_listing:" + custom_id.rsplit(":", 1)[-1])
        elif custom_id.startswith("buy_listing:"):
            await self._handle_buy_listing(interaction, custom_id)
        elif custom_id.startswith("fav_listing:"):
            await self._handle_fav_listing(interaction, custom_id)
        elif custom_id.startswith("offer_listing:"):
            await self._handle_offer_listing(interaction, custom_id)
        elif custom_id.startswith("relist_restore:"):
            handler = getattr(self, "handle_relist_restore", None)
            if handler is not None:
                await handler(interaction, custom_id.split(":", 1)[1])
        elif custom_id.startswith("block_seller:"):
            await self._handle_block_seller(interaction, custom_id)
        elif custom_id.startswith("unblock_seller:"):
            await self._handle_unblock_seller(interaction, custom_id)
        elif custom_id.startswith("check_avail:"):
            await self._handle_check_avail(interaction, custom_id)

    async def _test_phase_ok(self, feature: str, interaction: discord.Interaction) -> bool:
        """Testphase (Standard-aus, noch nicht freigegeben): Admins + Besitzer dürfen schon.
        Gestört (mark_broken) gilt dagegen für alle."""
        from bot.features import DEFAULT_OFF, broken_reason, switched_off
        from bot.permissions import is_admin

        if feature not in DEFAULT_OFF or broken_reason(feature) is not None:
            return False
        return await switched_off(feature) and await is_admin(self, interaction)

    async def _handle_check_avail(self, interaction: discord.Interaction, custom_id: str) -> None:
        """🔄 Verfügbarkeit prüfen: Artikelseite live lesen (aktiv / reserviert / verkauft / gelöscht).
        Antwort nur für den Klickenden; der Stand kommt zusätzlich für alle in die Fußzeile des Treffers."""
        from bot import availability
        from bot.features import unavailable_text
        from scraper.vinted_client import VintedBlockedError

        try:
            listing_id = int(custom_id.split(":")[1])
        except (IndexError, ValueError):
            await interaction.response.send_message("Ungültiger Button.", ephemeral=True)
            return
        if self.vinted is None:
            await interaction.response.send_message("⏳ Der Bot startet gerade noch, bitte gleich nochmal.",
                                                    ephemeral=True)
            return
        async with session_scope() as db:
            row = await db.get(Listing, listing_id)
            info = None if row is None else dict(item_id=str(row.vinted_item_id), url=row.url, title=row.title,
                                                  price=row.price_amount, currency=row.price_currency or "EUR")
        if info is None:
            await interaction.response.send_message("Das Inserat ist nicht mehr gespeichert.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            status, when = await availability.fetch(self.vinted, info["item_id"], info["url"])
        except VintedBlockedError:
            left = self.vinted.details_pause_left() if hasattr(self.vinted, "details_pause_left") else 0
            await interaction.followup.send(
                "⏳ Vinted bremst gerade die Artikelseiten - **Verfügbarkeit prüfen** geht "
                + (f"in ca. {max(1, round(left / 60))} min" if left > 60 else "gleich")
                + f" wieder.\nSelbst nachsehen: [Zum Inserat]({info['url']})", ephemeral=True, suppress_embeds=True)
            return
        except Exception as exc:  # noqa: BLE001 - Netz/Vinted-Fehler -> ehrlich sagen
            logger.info("Verfügbarkeit %s nicht geprüft: %s", info["item_id"], exc)
            await interaction.followup.send(unavailable_text("verfuegbar", "Vinted hat nicht geantwortet")
                                            + f"\nSelbst nachsehen: [Zum Inserat]({info['url']})",
                                            ephemeral=True, suppress_embeds=True)
            return
        logger.info("Verfügbarkeit %s geprüft von %s: %s", info["item_id"], interaction.user.id, status.get("status"))
        line = availability.footer_line(status.get("status") or "", when)
        shared = False
        if line and interaction.message is not None and interaction.message.embeds:
            embeds = [e.copy() for e in interaction.message.embeds]
            main = embeds[0]
            old = main.footer.text if main.footer else None
            new = availability.with_footer_line(old, line)
            if new != old:
                main.set_footer(text=new, icon_url=main.footer.icon_url if main.footer else None)
                shared = await self._edit_hit_embeds(interaction.message, embeds)
            else:
                shared = True
        await interaction.followup.send(
            availability.answer_text(status, title=info["title"], url=info["url"], old_price=info["price"],
                                     currency=info["currency"], when=when, shared=shared),
            ephemeral=True, suppress_embeds=True)

    async def _edit_hit_embeds(self, message, embeds) -> bool:
        """Treffer-Nachricht für alle ändern. Von einem Webhook gesendet -> über ihn bearbeiten."""
        try:
            if message.webhook_id:
                notifier = getattr(self, "notifier", None)
                pool = getattr(notifier, "_pool", None)
                hook = pool.sender_of(message.id) if pool is not None else None
                if hook is None:
                    hook = await self.fetch_webhook(message.webhook_id)   # eigener Webhook -> hat den Schlüssel
                await hook.edit_message(message.id, embeds=embeds)
            else:
                await message.edit(embeds=embeds)
            return True
        except Exception as exc:
            logger.info("Treffer-Nachricht %s nicht geändert: %s", getattr(message, "id", "?"), exc)
            return False

    async def _handle_block_seller(self, interaction: discord.Interaction, custom_id: str) -> None:
        """🚫 Verkäufer sperren. Eigener Filter (/filter_neu) -> nur für den Klickenden;
        Filter eines anderen bzw. aus dem Dashboard -> nur Admins, dann für ALLE Filter."""
        from bot.permissions import DENIED_TEXT, is_admin
        from scraper import seller_blocks

        try:
            _, listing_id, filter_id = custom_id.split(":")
            listing_id, filter_id = int(listing_id), int(filter_id)
        except ValueError:
            await interaction.response.send_message("Ungültiger Button.", ephemeral=True)
            return
        uid = str(interaction.user.id)
        async with session_scope() as db:
            listing = await db.get(Listing, listing_id)
            search_filter = await db.get(SearchFilter, filter_id)
            seller_id = listing.seller_id if listing else None
            login = (listing.seller_login if listing else "") or ""
            filter_owner = search_filter.discord_owner_id if search_filter else ""
        if not seller_id:
            await interaction.response.send_message("Zu diesem Inserat ist kein Verkäufer gespeichert.", ephemeral=True)
            return
        if filter_owner and filter_owner == uid:
            scope, where = uid, "in **deinen eigenen Filtern**"
        elif await is_admin(self, interaction):
            scope, where = seller_blocks.GLOBAL, "für **alle Filter** (Admin-Sperre)"
        else:
            await interaction.response.send_message(
                DENIED_TEXT + "\nIn deinem eigenen Kanal (`/filter_neu`) kannst du Verkäufer selbst sperren.",
                ephemeral=True)
            return
        new = await seller_blocks.block(seller_id, login, scope, uid)
        name = f"**{login}**" if login else f"Verkäufer {seller_id}"
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Rückgängig", emoji="↩️", style=discord.ButtonStyle.secondary,
                                        custom_id=f"unblock_seller:{seller_id}:{'all' if scope == '' else 'me'}"))
        text = (f"🚫 {name} ist jetzt {where} gesperrt - seine Artikel werden nicht mehr gemeldet."
                if new else f"ℹ️ {name} war {where} schon gesperrt.")
        await interaction.response.send_message(
            text + "\n-# Liste und Freigeben: `/einstellungen` → 🚫 Gesperrte Verkäufer", view=view, ephemeral=True)

    async def _handle_unblock_seller(self, interaction: discord.Interaction, custom_id: str) -> None:
        from scraper import seller_blocks

        try:
            _, seller_id, which = custom_id.split(":")
        except ValueError:
            await interaction.response.send_message("Ungültiger Button.", ephemeral=True)
            return
        if which == "all":
            if not await require_admin(self, interaction):
                return
            scope = seller_blocks.GLOBAL
        else:
            scope = str(interaction.user.id)
        removed = await seller_blocks.unblock(seller_id, scope)
        await interaction.response.send_message(
            "↩️ Sperre aufgehoben." if removed else "Der Verkäufer war nicht (mehr) gesperrt.", ephemeral=True)

    async def _own_account_and_listing(self, interaction: discord.Interaction, custom_id: str):
        """Shared checks for ❤️/💸: clicker has a linked account (/setup) and the listing exists.
        Answers the interaction itself and returns None if something is missing."""
        user_id = str(interaction.user.id)
        account = await self.buyer.registry.get(user_id) if self.buyer else None
        if account is None:
            await interaction.response.send_message(
                "Du hast noch kein Vinted-Konto verknüpft. Nutze **/setup** (dauert 1 Minute).", ephemeral=True)
            return None
        if not await _is_allowed(user_id):
            await interaction.response.send_message("⛔ Du bist dafür nicht freigeschaltet.", ephemeral=True)
            return None
        try:
            listing_id = int(custom_id.split(":")[1])
        except (ValueError, IndexError):
            await interaction.response.send_message("Ungültiger Button.", ephemeral=True)
            return None
        async with session_scope() as db:
            listing = await db.get(Listing, listing_id)
            if listing is None:
                await interaction.response.send_message("Inserat nicht mehr in der Datenbank.", ephemeral=True)
                return None
            info = dict(item_id=listing.vinted_item_id, seller_id=listing.seller_id, price=listing.price_amount,
                        currency=listing.price_currency or "EUR", url=listing.url, title=listing.title)
        return account, info

    async def _handle_fav_listing(self, interaction: discord.Interaction, custom_id: str) -> None:
        """❤️ Favourite ON VINTED with the clicker's own account (not the dashboard)."""
        found = await self._own_account_and_listing(interaction, custom_id)
        if found is None:
            return
        account, info = found
        await interaction.response.defer(ephemeral=True, thinking=True)
        from scraper.item_actions import toggle_favourite

        try:
            await toggle_favourite(account, info["item_id"])
        except (VintedApiError, VintedAuthError) as exc:
            await interaction.followup.send(_vinted_failure_text("favorit", exc), ephemeral=True)
            return
        except Exception:
            from bot.features import unavailable_text

            logger.exception("Vinted-Favorit für Artikel %s fehlgeschlagen", info["item_id"])
            await interaction.followup.send(unavailable_text("favorit"), ephemeral=True)
            return
        await interaction.followup.send(
            f"❤️ **{(info['title'] or 'Artikel')[:80]}** ist jetzt in deinen Vinted-Favoriten.\n"
            "-# Nochmal klicken nimmt ihn wieder raus.", ephemeral=True)

    async def _handle_offer_listing(self, interaction: discord.Interaction, custom_id: str) -> None:
        """💸 Opens a small form: percentage below the price -> offer to the seller."""
        found = await self._own_account_and_listing(interaction, custom_id)
        if found is None:
            return
        account, info = found
        if info["price"] is None or not info["seller_id"]:
            await interaction.response.send_message("Für dieses Inserat fehlt Preis oder Verkäufer.", ephemeral=True)
            return
        await interaction.response.send_modal(OfferModal(account, info))

    async def _handle_buy_listing(self, interaction: discord.Interaction, custom_id: str) -> None:
        """🚀 Autobuy: prepares the checkout on the clicker's OWN account and
        answers right away (only visible to them) with the pay link."""
        user_id = str(interaction.user.id)
        if self.buyer is None or await self.buyer.registry.get(user_id) is None:
            await interaction.response.send_message(
                "Du hast noch kein Vinted-Konto verknüpft. Nutze **/setup** (dauert 1 Minute).", ephemeral=True)
            return
        if not await _is_allowed(user_id):
            await interaction.response.send_message("⛔ Du bist für Autobuy nicht freigeschaltet.", ephemeral=True)
            return
        try:
            listing_id = int(custom_id.split(":")[1])
        except (ValueError, IndexError):
            await interaction.response.send_message("Ungültiger Button.", ephemeral=True)
            return

        from bot.features import switched_off, unavailable_text

        await interaction.response.defer(ephemeral=True, thinking=True)
        async with session_scope() as db:
            listing = await db.get(Listing, listing_id)
            if listing is None:
                await interaction.followup.send("Inserat nicht mehr in der Datenbank.", ephemeral=True)
                return
            info = dict(item_id=listing.vinted_item_id, seller_id=listing.seller_id, price=listing.price_amount,
                        currency=listing.price_currency, url=listing.url, title=listing.title,
                        image=(listing.image_urls or [None])[0], seller_login=listing.seller_login)

        def open_view() -> discord.ui.View:
            v = discord.ui.View()
            v.add_item(discord.ui.Button(label="Inserat öffnen", style=discord.ButtonStyle.link, url=info["url"]))
            return v

        # Von Hand ausgeschaltet (/admin funktion) -> sofort ehrlich sagen, nichts bei Vinted anfragen
        if await switched_off("autobuy"):
            await interaction.followup.send(unavailable_text("autobuy") + "\nDu kannst den Artikel direkt auf Vinted kaufen:",
                                            view=open_view(), ephemeral=True)
            return

        # Verkäuferland (für die gespeicherte Abholstelle) parallel holen - die Kasse wartet nicht darauf.
        country_task = asyncio.create_task(self._seller_country(info["seller_id"], info["url"]))
        try:
            result = await self.buyer.prepare_checkout(
                discord_user_id=user_id, vinted_item_id=info["item_id"], seller_id=info["seller_id"], mode="manual",
                seller_country=country_task, listing_id=listing_id, price_amount=info["price"],
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Autobuy für Artikel %s abgestürzt", info["item_id"])
            country_task.cancel()
            await interaction.followup.send(
                "⏳ **🚀 Autobuy ist gerade vorübergehend nicht verfügbar** (Fehler wurde gemeldet).\n"
                "Du kannst den Artikel direkt auf Vinted kaufen:", view=open_view(), ephemeral=True)
            return
        if not country_task.done():
            country_task.cancel()
        if not (result.ok and result.checkout_url):
            if result.attempt_id is None:   # Prüfung vorher (kein Konto, Tageslimit, läuft schon) - kein Ausfall
                await interaction.followup.send(f"❌ {result.error}", view=open_view(), ephemeral=True)
                return
            # Vinted hat abgelehnt / Fehler -> klar als „vorübergehend nicht verfügbar“ melden
            error = str(result.error or "")
            await interaction.followup.send(
                "⏳ **🚀 Autobuy ist gerade vorübergehend nicht verfügbar.**\n"
                + (f"-# Grund: {error[:300]}\n" if error else "")
                + "Du kannst den Artikel direkt auf Vinted kaufen:", view=open_view(), ephemeral=True)
            return

        embed, view = build_checkout_dm(
            title=info["title"], item_url=info["url"], image_url=info["image"], seller_login=info["seller_login"],
            result=result,
            price_fallback=f"{info['price']:.2f} {info['currency']}" if info["price"] is not None else None,
        )
        # Sofort hier antworten (nur der Klickende sieht es) - kein Umweg über die Privatnachrichten.
        # Der Knopf "Jetzt bezahlen" öffnet die Vinted-Kasse im eigenen Browser bzw. in der App;
        # bezahlt wird dort von dir selbst (mit 3D-Secure), nie vom Bot.
        await interaction.followup.send(
            "⏳ **🚀 Autobuy ist gerade vorübergehend nicht verfügbar** - Vinted sperrt die Kasse für Bots mit "
            "einem Captcha.\n✅ Die **Kauf-Anfrage beim Verkäufer steht aber schon**. Schnell sein (nicht reserviert, "
            "wer zuerst zahlt, kauft): unten tippen → im Chat **Kaufen** → bezahlen:" if result.via_chat
            else ("🚀 **Autobuy: Kasse ist offen**"
                  + (f" - Abholstelle **{result.pickup_point}** ist gesetzt" if result.pickup_point else
                     " - keine gespeicherte Abholstelle für dieses Land (einmal `/setup` → 📍 Abholstelle)")
                  + ". Tippe auf **Jetzt bezahlen**, dann nur noch mit **3D-Secure** bestätigen:"),
                                        embed=embed, view=view, ephemeral=True)
        try:  # zusätzlich als Privatnachricht, damit der Link nicht verloren geht
            await interaction.user.send(embed=embed, view=view)
        except discord.HTTPException:
            pass

    async def _seller_country(self, seller_id, url: str) -> str | None:
        if not (self.vinted and seller_id):
            return None
        host = re.sub(r"^https?://(www\.)?", "", url).split("/")[0] or "vinted.de"
        try:
            return (await self.vinted.seller_details(seller_id, host)).get("seller_country")
        except Exception:
            return None

    async def send_checkout_dm(self, discord_user_id: str, *, embed: discord.Embed, view: discord.ui.View) -> None:
        user = self.get_user(int(discord_user_id)) or await self.fetch_user(int(discord_user_id))
        await user.send(embed=embed, view=view)

    async def _handle_save_listing(self, interaction: discord.Interaction, custom_id: str) -> None:
        try:
            _, owner_id_str, listing_id_str = custom_id.split(":")
            owner_id, listing_id = int(owner_id_str), int(listing_id_str)
        except (ValueError, IndexError):
            logger.warning("Malformed save_listing custom_id: %r", custom_id)
            await interaction.response.send_message("Ungültiger Button.", ephemeral=True)
            return

        try:
            async with session_scope() as db:
                existing = await db.execute(
                    select(FavoriteListing.id).where(
                        FavoriteListing.user_id == owner_id,
                        FavoriteListing.listing_id == listing_id,
                    )
                )
                if existing.scalar_one_or_none() is not None:
                    await interaction.response.send_message("Schon gemerkt ⭐", ephemeral=True)
                    return
                db.add(FavoriteListing(user_id=owner_id, listing_id=listing_id))
            await interaction.response.send_message("Gemerkt ⭐ (im Dashboard unter „Favoriten“)", ephemeral=True)
        except Exception:
            logger.exception("Failed to save favorite for listing %s", listing_id)
            if not interaction.response.is_done():
                await interaction.response.send_message("Konnte nicht gespeichert werden.", ephemeral=True)
