"""
Discord layouts.

* ``build_embeds`` / ``build_view`` - the listing alert (reference design:
  seller as author, flag + title + total price, description preview,
  2-column emoji fields, image gallery, filter in the footer).
  The image gallery trick: several embeds sharing the same ``url`` are
  grouped by Discord into one message with an image grid.
* ``build_checkout_dm`` - the private "confirm your payment" message sent
  after (auto)buy prepared the Vinted checkout.

Buttons: 🚀 Autobuy (prepares the checkout on the clicking user's own
account, see scraper/buyer.py), ⭐ Merken (own database only), 🔍 Ansehen and
👤 Verkäufer (plain links).
"""

from __future__ import annotations

import discord

from database.models import SearchFilter
from filters.schemas import ParsedListing

ACCENT_COLOR = discord.Color.from_rgb(9, 119, 130)  # Vinted-ish teal
CHECKOUT_COLOR = discord.Color.from_rgb(0, 100, 210)
IMAGES_PER_LISTING = 3
DESCRIPTION_MAX_LINES = 3
DESCRIPTION_MAX_CHARS = 300

_LABELS = {
    "de": {
        "price": "💰 Preis", "brand": "🏷️ Marke", "size": "📏 Größe", "condition": "✨ Zustand",
        "published": "⏱️ Hochgeladen", "reviews": "🌟 Bewertungen", "no_reviews": "keine",
        "autobuy": "Autobuy", "save": "Merken", "favourite": "Favorit", "offer": "Angebot", "view": "Ansehen", "seller": "Verkäufer", "block": "Verkäufer sperren", "avail": "Verfügbarkeit prüfen", "unknown": "❓",
    },
    "en": {
        "price": "💰 Price", "brand": "🏷️ Brand", "size": "📏 Size", "condition": "✨ Condition",
        "published": "⏱️ Published", "reviews": "🌟 Reviews", "no_reviews": "none",
        "autobuy": "Autobuy", "save": "Save", "favourite": "Favourite", "offer": "Offer", "view": "View", "seller": "Seller", "block": "Block seller", "avail": "Check availability", "unknown": "❓",
    },
}


def _labels(locale: str) -> dict[str, str]:
    return _LABELS.get(locale, _LABELS["de"])


def flag(country_code: str | None) -> str:
    """'IT' -> 🇮🇹 (regional indicator symbols)."""
    code = (country_code or "").strip().upper()
    if len(code) != 2 or not code.isalpha():
        return ""
    if code == "UK":
        code = "GB"
    return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in code)


def short_description(text: str) -> str:
    """First few lines of the seller's description."""
    lines = [line.strip() for line in (text or "").replace("\r", "").split("\n") if line.strip()]
    if not lines:
        return ""
    short = "\n".join(lines[:DESCRIPTION_MAX_LINES])
    cut = len(lines) > DESCRIPTION_MAX_LINES or len(short) > DESCRIPTION_MAX_CHARS
    short = short[:DESCRIPTION_MAX_CHARS].rstrip()
    return short + (" **[…]**" if cut else "")


def _money(amount: float | None, currency: str) -> str:
    if amount is None:
        return "-"
    symbol = {"EUR": "€", "GBP": "£", "USD": "$"}.get(currency, currency)
    return f"{amount:.2f} {symbol}"


def _price_field(listing: ParsedListing) -> str:
    if listing.price_amount is None:
        return "-"
    text = f"**{_money(listing.price_amount, listing.price_currency)}**"
    fee = listing.service_fee
    if fee is None and listing.total_price is not None:
        fee = round(listing.total_price - listing.price_amount, 2)
    if fee:
        text += f" (+ {_money(fee, listing.price_currency)})"
    elif listing.shipping_price:
        text += f" (+ {_money(listing.shipping_price, listing.price_currency)})"
    return text


def _stars(rating: float | None, count: int | None, labels: dict[str, str]) -> str:
    if not count:
        return labels["no_reviews"]
    full = int(round(rating or 0))
    stars = "⭐" * max(0, min(5, full)) if rating is not None else ""
    return f"{stars} ({count})" if count is not None else (stars or labels["no_reviews"])


def headline(listing: ParsedListing) -> str:
    total = listing.total_price if listing.total_price is not None else listing.price_amount
    prefix = flag(listing.seller_country)
    title = (listing.title or "Vinted").strip()
    price = f" | {_money(total, listing.price_currency)}" if total is not None else ""
    head = f"{prefix} {title}" if prefix else title
    max_title = 256 - len(price) - 1
    return (head[:max_title] + price) if len(head) > max_title else head + price


def build_embeds(listing: ParsedListing, search_filter: SearchFilter) -> list[discord.Embed]:
    labels = _labels(search_filter.language)

    main = discord.Embed(title=headline(listing), url=listing.url, color=ACCENT_COLOR)
    if listing.seller_login:
        main.set_author(name=listing.seller_login, url=listing.seller_url or None,
                        icon_url=listing.seller_photo_url or None)
    desc = short_description(listing.description)
    if desc:
        main.description = desc

    main.add_field(name=labels["brand"], value=listing.brand or labels["unknown"], inline=True)
    main.add_field(name=labels["size"], value=listing.size or labels["unknown"], inline=True)
    main.add_field(name=labels["condition"], value=listing.condition or labels["unknown"], inline=True)
    if listing.published_at:
        # <t:..:R> is rendered by the Discord app as a live, counting timer ("vor 12 Sekunden").
        main.add_field(name=labels["published"], value=f"<t:{int(listing.published_at.timestamp())}:R>", inline=True)
        main.timestamp = listing.published_at
    if listing.seller_rating is not None or listing.seller_reviews_count:
        main.add_field(name=labels["reviews"],
                       value=_stars(listing.seller_rating, listing.seller_reviews_count, labels), inline=True)
    main.add_field(name=labels["price"], value=_price_field(listing), inline=True)

    footer = f"🔗 {search_filter.name}"
    if getattr(listing, "found_early", False):
        footer = f"⚡ Früh entdeckt – noch vor der Vinted-Suche · {footer}"
    if listing.insight_note:
        footer = f"{listing.insight_note}\n{footer}"
    main.set_footer(text=footer[:2048])

    images = listing.image_urls[:IMAGES_PER_LISTING]
    if images:
        main.set_image(url=images[0])
    embeds = [main]
    for extra_image in images[1:]:
        gallery = discord.Embed(url=listing.url, color=ACCENT_COLOR)
        gallery.set_image(url=extra_image)
        embeds.append(gallery)
    return embeds


def build_view(
    listing: ParsedListing, search_filter: SearchFilter, db_listing_id: int, *, show_buy: bool = True,
    show_avail: bool = False,
) -> discord.ui.View:
    labels = _labels(search_filter.language)
    view = discord.ui.View(timeout=None)

    if show_buy:
        view.add_item(discord.ui.Button(
            # 🚀 Autobuy: legt auf dem Konto des Klickenden die Kauf-Anfrage an, öffnet die Kasse, setzt die
            # gespeicherte Abholstelle - der Nutzer bestätigt nur noch mit 3D-Secure (wie Vinteds eigener
            # "Kaufen"-Knopf) und zeigt sofort den Link, der die Kasse im eigenen Chrome/der App öffnet.
            label=labels["autobuy"], style=discord.ButtonStyle.success, emoji="🚀",
            custom_id=f"buy_listing:{db_listing_id}",
        ))
        # 💸 price offer in percent, sent with the clicker's own Vinted account
        view.add_item(discord.ui.Button(
            label=labels["offer"], style=discord.ButtonStyle.primary, emoji="💸",
            custom_id=f"offer_listing:{db_listing_id}",
        ))
    # ❤️ favourite ON VINTED (clicker's own account) - replaces the old dashboard
    # "Merken" button (save_listing:<owner>:<id>, still handled for old messages).
    # The ids are handled in bot.client without this View staying in memory.
    view.add_item(discord.ui.Button(
        label=labels["favourite"], style=discord.ButtonStyle.primary, emoji="❤️",
        custom_id=f"fav_listing:{db_listing_id}",
    ))
    view.add_item(discord.ui.Button(label=labels["view"], style=discord.ButtonStyle.link, emoji="🔍", url=listing.url))
    if listing.seller_url:
        view.add_item(discord.ui.Button(label=labels["seller"], style=discord.ButtonStyle.link, emoji="👤",
                                        url=listing.seller_url))
    if show_avail:
        # 🔄 Verfügbarkeit prüfen: Artikelseite live lesen (aktiv/reserviert/verkauft) - bot.availability
        view.add_item(discord.ui.Button(
            label=labels["avail"], style=discord.ButtonStyle.secondary, emoji="🔄",
            custom_id=f"check_avail:{db_listing_id}",
        ))
    if listing.seller_id:
        # 🚫 Verkäufer sperren: im eigenen Filter persönlich, sonst nur Admins (für alle) - bot.client
        view.add_item(discord.ui.Button(
            label=labels["block"], style=discord.ButtonStyle.secondary, emoji="🚫",
            custom_id=f"block_seller:{db_listing_id}:{search_filter.id}",
        ))
    return view


# --------------------------------------------------------------------------
# Private "confirm payment" message
# --------------------------------------------------------------------------

def build_checkout_dm(
    *, title: str, item_url: str, image_url: str | None, seller_login: str | None, result,
    price_fallback: str | None = None, auto: bool = False,
) -> tuple[discord.Embed, discord.ui.View]:
    """``result`` is a scraper.buyer.CheckoutResult with ok=True."""
    via_chat = getattr(result, "via_chat", False)
    pay_url = getattr(result, "pay_url", None)
    if via_chat and pay_url:
        head = "🚀 Autobuy: nur noch bezahlen (nicht reserviert)" if auto else "🛒 Nur noch bezahlen"
        description = (
            f"👉 **[JETZT BEZAHLEN]({pay_url})**\n"
            "Öffnet direkt die Vinted-Kasse: Abholstelle prüfen, **Bezahlen** tippen, fertig. "
            "Wer zuerst bezahlt, bekommt den Artikel.\n"
            f"Lädt die Kasse nicht? → [Chat öffnen]({result.checkout_url}) und dort auf **Kaufen** tippen."
        )
    elif via_chat:
        head = "🚀 Autobuy: Kauf angefragt" if auto else "🛒 Kauf angefragt"
        description = (
            f"👉 **[ZUM KAUF]({result.checkout_url})**\n"
            "Im Chat auf **Kaufen** tippen und die Zahlung auf Vinted bestätigen - erst dann ist der "
            "Kauf abgeschlossen. Der Artikel ist **nicht reserviert**: Wer zuerst bezahlt, bekommt ihn."
        )
    else:
        head = "🚀 Autobuy: Kasse bereit" if auto else "🛒 Kasse bereit"
        description = (
            f"👉 **[WEITER ZUR ZAHLUNG]({result.checkout_url})**\n"
            "Bestätige die Zahlung auf Vinted - erst dann ist der Kauf abgeschlossen. "
            "Wer zuerst bezahlt, bekommt den Artikel."
        )
    embed = discord.Embed(
        title=head,
        description=description,
        url=pay_url or result.checkout_url, color=CHECKOUT_COLOR,
    )

    def add(name: str, value: str | None) -> None:
        embed.add_field(name=name, value=(value or "–")[:1024], inline=False)

    add("🏷️ Artikel", title)
    add("💸 Gesamtpreis", result.total or price_fallback)
    shipping = result.carrier
    if shipping and result.shipping_price:
        shipping = f"{shipping}\n{result.shipping_price}"
    add("📦 Versanddienstleister", shipping or "wird auf Vinted gewählt")
    add("👤 Verkäufer", seller_login)
    add("💳 Zahlungsmethode", result.payment_method or "wird auf Vinted gewählt")
    add("🔑 Konto", result.account_login)
    add("📍 Abholstelle", result.pickup_point or (
        "in der Kasse wählen (Vinted merkt sich deine letzte)" if via_chat
        else "nicht gesetzt - /setup → 📍 Abholstelle"))
    add("🔗 Links", f"[Artikel ansehen]({item_url})\n[{'Chat öffnen' if via_chat else 'Bestellung ansehen'}]({result.checkout_url})")
    if image_url:
        embed.set_image(url=image_url)
    embed.set_footer(text="Der Bot bezahlt nie selbst - nur du bestätigst die Zahlung.")

    view = discord.ui.View(timeout=None)
    if pay_url:
        view.add_item(discord.ui.Button(label="Jetzt bezahlen", emoji="💳", style=discord.ButtonStyle.link, url=pay_url))
        view.add_item(discord.ui.Button(label="Chat (Ersatz)", emoji="💬", style=discord.ButtonStyle.link,
                                        url=result.checkout_url))
    else:
        view.add_item(discord.ui.Button(label="Zum Kauf (Chat öffnen)" if via_chat else "Zahlung bestätigen", emoji="💳",
                                        style=discord.ButtonStyle.link,
                                        url=result.checkout_url))
    view.add_item(discord.ui.Button(label="Artikel ansehen", emoji="🔍", style=discord.ButtonStyle.link, url=item_url))
    return embed, view


