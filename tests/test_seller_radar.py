"""Verkäufer-Radar: Artikel aus dem Kleiderschrank melden, bevor Vinteds Suche sie zeigt."""
import asyncio
from types import SimpleNamespace

import scraper.seller_radar as radar_mod
from filters.schemas import ParsedListing
from scraper.seller_radar import SellerRadar, build_rule, norm


def _filter(**kw):
    base = dict(id=2, country="de", price_min=None, price_max=None, source_url="")
    base.update(kw)
    return SimpleNamespace(**base)


def _listing(item_id="10", **kw):
    base = dict(vinted_item_id=item_id, country="de", title="Polo Ralph Lauren Poloshirt",
                url=f"https://www.vinted.de/items/{item_id}-polo", price_amount=12.0,
                brand="Polo Ralph Lauren", size="M", seller_id="77")
    base.update(kw)
    return ParsedListing(**base)


POLO_URL = ("https://www.vinted.de/catalog?catalog[]=5492&order=newest_first&brand_ids[]=4273&price_to=25"
            "&currency=EUR&size_ids[]=207&size_ids[]=208")
POLO_DETAILS = {"brand_id": "4273", "catalog_ids": ["5", "2050", "76", "5492"],
                "catalog_titles": ["Herren", "Kleidung", "Polohemden"]}


def test_norm():
    assert norm("Levi's 501") == "levis 501"
    assert norm("  Größe-M ") == "grosse m"


def test_rule_from_link():
    rule = build_rule(_filter(source_url=POLO_URL))
    assert rule.catalogs == {"5492"} and rule.brands == {"4273"} and rule.sizes
    assert rule.price_to == 25.0 and rule.domain == "vinted.de" and rule.words == []


def test_unsupported_link_is_left_to_the_search():
    assert build_rule(_filter(source_url="https://www.vinted.de/catalog?status_ids[]=6&price_to=20")) is None


def test_polo_filter_matches_exactly():
    radar = SellerRadar(client=None, poller=None)
    rule = build_rule(_filter(source_url=POLO_URL))
    radar.observe(2, [_listing("1", size="M"), _listing("2", size="L")], baseline=True)
    assert radar.prefilter(rule, _listing("3", size="M"))
    assert not radar.prefilter(rule, _listing("4", size="XXL"))           # Größe nie in der Suche gesehen
    assert not radar.prefilter(rule, _listing("5", price_amount=30.0))    # zu teuer
    assert not radar.prefilter(rule, _listing("6", brand="Tommy Hilfiger"))
    assert radar.full_match(rule, _listing("3"), POLO_DETAILS)
    hoodie = dict(POLO_DETAILS, catalog_ids=["5", "2050", "79", "1812"])
    assert not radar.full_match(rule, _listing("3"), hoodie)              # andere Kategorie
    assert not radar.full_match(rule, _listing("3"), dict(POLO_DETAILS, brand_id="88"))


def test_search_words_use_title_description_and_category():
    rule = build_rule(_filter(source_url="https://www.vinted.de/catalog?search_text=levis+herren+501&price_to=15.00"))
    radar = SellerRadar(client=None, poller=None)
    jeans = _listing("9", title="Jeans 501", brand="Levi's", price_amount=10.0)
    assert radar.prefilter(rule, jeans)
    assert radar.full_match(rule, jeans, {"catalog_titles": ["Herren", "Jeans"]})
    assert not radar.full_match(rule, jeans, {"catalog_titles": ["Damen", "Jeans"]})
    assert not radar.prefilter(rule, _listing("8", title="Pulli", brand="H&M", price_amount=10.0))


def test_new_seller_items_in_search_start_watching():
    radar = SellerRadar(client=None, poller=None)
    radar.observe(1, [_listing("1", seller_id="a")], baseline=False)  # erster Blick = nur merken
    assert radar.watched_count == 0
    radar.observe(1, [_listing("1", seller_id="a"), _listing("2", seller_id="b")], baseline=False)
    assert set(radar._watched) == {"b"}
    radar.observe(1, [_listing("3", seller_id="c")], baseline=False, is_fresh=lambda _id: False)
    assert "c" not in radar._watched  # hochgeschobener alter Artikel


def test_wardrobe_new_item_is_delivered_early(monkeypatch):
    delivered = []

    class Client:
        def __init__(self):
            self.rounds = [
                [{"id": 100, "title": "Polo Ralph Lauren", "price": {"amount": "12.0"}, "url": "https://www.vinted.de/items/100",
                  "item_box": {"first_line": "Polo Ralph Lauren", "second_line": "M · Sehr gut"}, "user": {"id": 77}}],
                [{"id": 105, "title": "Polo Ralph Lauren Shirt", "price": {"amount": "15.0"}, "url": "https://www.vinted.de/items/105",
                  "item_box": {"first_line": "Polo Ralph Lauren", "second_line": "M · Sehr gut"}, "user": {"id": 77}},
                 {"id": 104, "title": "Entwurf", "is_draft": True, "price": {"amount": "1"}},
                 {"id": 100, "title": "Polo Ralph Lauren", "price": {"amount": "12.0"}, "url": "https://www.vinted.de/items/100",
                  "item_box": {"first_line": "Polo Ralph Lauren", "second_line": "M · Sehr gut"}, "user": {"id": 77}}],
            ]

        async def seller_wardrobe(self, seller_id, domain):
            return self.rounds.pop(0)

        async def item_details(self, url):
            return dict(POLO_DETAILS, description="schönes Polo")

    class Poller:
        _stopping = False
        _blocked_until = 0.0

        @staticmethod
        def _apply_details(listing, details):
            listing.description = details.get("description", "")

        async def deliver_early(self, filter_id, listing, details):
            delivered.append((filter_id, listing.vinted_item_id, listing.found_early))
            return True

    radar = SellerRadar(Client(), Poller())
    radar._settings_at = radar._regulars_at = 1e18  # keine DB/Einstellungen im Test
    radar._rules, radar._rules_at = [build_rule(_filter(source_url=POLO_URL))], 1e18
    radar.observe(2, [_listing("1", size="M")], baseline=True)
    radar.watch("77", "vinted.de")

    async def run():
        await radar._tick()                    # Ausgangslage: Artikel 100 war schon da
        radar._watched["77"].next_due = 0
        await radar._tick()                    # Artikel 105 ist neu
        await asyncio.gather(*radar._tasks)
    asyncio.run(run())
    assert delivered == [(2, "105", True)]


def test_block_pauses_only_the_radar():
    class Client:
        async def seller_wardrobe(self, seller_id, domain):
            raise radar_mod.VintedBlockedError("Kleiderschrank: HTTP 429")

    radar = SellerRadar(Client(), SimpleNamespace(_stopping=False, _blocked_until=0.0))
    radar._settings_at = radar._regulars_at = 1e18
    radar.watch("77", "vinted.de")
    asyncio.run(radar._tick())
    assert radar._paused_until > 0 and radar._pause_streak == 1


def test_lead_time_is_measured_when_search_catches_up():
    radar = SellerRadar(client=None, poller=None)
    radar.observe(1, [_listing("1")], baseline=True)
    radar._early_sent["55"] = radar_mod.time.monotonic() - 90
    radar.observe(1, [_listing("55")], baseline=False)
    assert len(radar.leads) == 1 and 89 <= radar.leads[0] <= 95


def test_item_page_404_is_logged_quietly(caplog):
    """06.12.: Artikelseite 404/Netzabbruch -> kurze Info statt Fehlerbericht, nichts gemeldet."""
    import aiohttp

    delivered = []

    class Client:
        async def item_details(self, url):
            raise aiohttp.ClientResponseError(None, (), status=404, message="Not Found")

    class Poller:
        _stopping = False
        _blocked_until = 0.0

        async def deliver_early(self, *args):
            delivered.append(args)
            return True

    radar = SellerRadar(Client(), Poller())
    radar._rules, radar._rules_at = [build_rule(_filter(source_url=POLO_URL))], 1e18
    radar.observe(2, [_listing("1", size="M")], baseline=True)
    raw = {"id": 105, "title": "Polo Ralph Lauren Shirt", "price": {"amount": "15.0"},
           "url": "https://www.vinted.de/items/105",
           "item_box": {"first_line": "Polo Ralph Lauren", "second_line": "M · Sehr gut"}, "user": {"id": 77}}
    with caplog.at_level("INFO", logger="scraper.seller_radar"):
        asyncio.run(radar._handle_new(raw, "vinted.de"))
    assert delivered == []
    assert not [r for r in caplog.records if r.levelname == "ERROR"]
    assert any("HTTP 404" in r.getMessage() for r in caplog.records)
