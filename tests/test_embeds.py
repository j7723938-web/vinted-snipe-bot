from datetime import datetime, timezone

import discord

from bot.embeds import build_embeds, build_view
from database.models import SearchFilter
from filters.schemas import ParsedListing


def make_listing(**overrides) -> ParsedListing:
    defaults = dict(
        vinted_item_id="123", country="fr", title="Polo manche courte dri fit XS",
        url="https://www.vinted.fr/items/123", price_amount=45.0, price_currency="EUR",
        brand="Nike", size="XS", condition="Neu ohne Etikett", seller_login="verkaeufer_b",
        seller_rating=4.8, seller_reviews_count=654, shipping_price=2.95,
        seller_url="https://www.vinted.fr/member/999",
        image_urls=["https://img.example.com/1.jpg", "https://img.example.com/2.jpg", "https://img.example.com/3.jpg"],
        published_at=datetime.now(timezone.utc),
    )
    defaults.update(overrides)
    return ParsedListing(**defaults)


def make_filter(**overrides) -> SearchFilter:
    defaults = dict(id=7, owner_id=1, name="Nike Polos", language="de")
    defaults.update(overrides)
    return SearchFilter(**defaults)


class TestBuildEmbeds:
    def test_main_embed_has_expected_fields(self):
        embeds = build_embeds(make_listing(seller_country="IT"), make_filter())
        main = embeds[0]
        field_names = {f.name for f in main.fields}
        assert field_names == {"🏷️ Marke", "📏 Größe", "✨ Zustand", "⏱️ Hochgeladen", "🌟 Bewertungen", "💰 Preis"}
        assert main.url == "https://www.vinted.fr/items/123"
        assert main.title.startswith("🇮🇹 Polo")
        assert main.author.name == "verkaeufer_b"

    def test_timer_is_live_discord_timestamp(self):
        main = build_embeds(make_listing(), make_filter())[0]
        timer = next(f for f in main.fields if f.name == "⏱️ Hochgeladen")
        assert timer.value.startswith("<t:") and timer.value.endswith(":R>")

    def test_price_shows_fee(self):
        main = build_embeds(make_listing(service_fee=2.95, total_price=47.95), make_filter())[0]
        price = next(f for f in main.fields if f.name == "💰 Preis")
        assert price.value == "**45.00 €** (+ 2.95 €)"
        assert main.title.endswith("| 47.95 €")

    def test_gallery_embeds_share_url(self):
        embeds = build_embeds(make_listing(image_urls=["1", "2", "3", "4"]), make_filter())
        assert len(embeds) == 3
        assert all(e.url == embeds[0].url for e in embeds)

    def test_missing_optional_fields_do_not_crash(self):
        listing = make_listing(seller_rating=None, seller_reviews_count=None, published_at=None, image_urls=[])
        embeds = build_embeds(listing, make_filter())
        assert len(embeds) == 1
        assert "🌟 Bewertungen" not in {f.name for f in embeds[0].fields}


class TestBuildView:
    def test_buttons(self):
        view = build_view(make_listing(), make_filter(owner_id=5), db_listing_id=42)
        by_label = {b.label: b for b in view.children}
        assert by_label["Autobuy"].custom_id == "buy_listing:42"
        assert by_label["Angebot"].custom_id == "offer_listing:42"
        assert by_label["Favorit"].custom_id == "fav_listing:42"
        assert "Merken" not in by_label
        assert by_label["Ansehen"].style == discord.ButtonStyle.link
        assert by_label["Verkäufer"].url == "https://www.vinted.fr/member/999"

    def test_no_seller_button_when_seller_url_missing(self):
        view = build_view(make_listing(seller_url=None), make_filter(), db_listing_id=1)
        assert "Verkäufer" not in [b.label for b in view.children]


def test_flag():
    from bot.embeds import flag
    assert flag("de") == "🇩🇪" and flag("UK") == "🇬🇧" and flag(None) == ""


def test_checkout_dm():
    from bot.embeds import build_checkout_dm
    from scraper.buyer import CheckoutResult

    r = CheckoutResult(True, checkout_url="https://www.vinted.de/checkout?purchase_id=1", total="13.79 EUR",
                       carrier="GLS", shipping_price="4.69 EUR", account_login="me")
    embed, view = build_checkout_dm(title="Polo", item_url="https://www.vinted.de/items/1", image_url=None,
                                    seller_login="s", result=r)
    names = [f.name for f in embed.fields]
    assert names[:3] == ["🏷️ Artikel", "💸 Gesamtpreis", "📦 Versanddienstleister"]
    assert view.children[0].url == r.checkout_url
