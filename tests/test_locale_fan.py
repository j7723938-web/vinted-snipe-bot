"""Sprach-Fächer: andere Vinted-Sprache zeigt neue Artikel oft früher - fremde Märkte aussortieren."""
import asyncio
from types import SimpleNamespace

import scraper.poller as poller_mod
from scraper.locale_fan import LocaleFan, parse_plan


def test_plan_rotation_own_language_every_second_round():
    fan = LocaleFan()
    plan = parse_plan(None)
    got = [fan.next_locale(1, "de", plan) for _ in range(6)]
    assert got == [None, "at", None, "fr", None, "nl"]
    assert parse_plan("aus") == [] and fan.next_locale(2, "de", []) is None


def test_foreign_sellers_need_learning():
    fan = LocaleFan()
    assert fan.allowed("de", "DE") and not fan.allowed("de", "FR") and not fan.allowed("de", None)
    for _ in range(3):
        fan.learn("de", "FR")
    assert fan.allowed("de", "fr")


def test_lead_is_measured_when_own_search_catches_up():
    fan = LocaleFan()
    fan.mark_secondary("5", "at")
    out = fan.seen_in_own_search(["4", "5"])
    assert [(i, loc) for i, _lead, loc in out] == [("5", "at")] and fan.seen_in_own_search(["5"]) == []


def _service(monkeypatch, sellers):
    class DB:
        def __init__(self): self.f = SimpleNamespace(id=1, is_active=True, discord_owner_id="", country="de", autobuy_enabled=False, autobuy_discord_user_id="",
                                                     total_matches=0)
        async def get(self, _m, _i): return self.f
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    db = DB()
    monkeypatch.setattr(poller_mod, "session_scope", lambda: db)
    monkeypatch.setattr(poller_mod.FilterMatcher, "matches", staticmethod(lambda l, f: True))

    async def no_blocks():
        return SimpleNamespace(blocked=lambda *_a: False)
    monkeypatch.setattr(poller_mod.seller_blocks, "snapshot", no_blocks)

    class Client:
        async def seller_details(self, seller_id, domain):
            return {"seller_country": sellers[seller_id]}

    svc = poller_mod.PollerService(Client(), SimpleNamespace(is_ready=lambda: True))
    registered, delivered = [], []

    async def fake_register(db, listing, sf, *, notify, created=None):
        registered.append(listing.vinted_item_id)
        return (len(registered), len(registered), listing)

    async def fake_deliver(pending, sf, known_details=None):
        delivered.extend(l.vinted_item_id for *_x, l in pending)
    svc._register_match = fake_register
    svc._deliver = fake_deliver
    return svc, registered, delivered


def _listing(item_id, seller):
    return SimpleNamespace(vinted_item_id=item_id, seller_id=seller, url="https://www.vinted.de/items/" + item_id,
                           seller_country=None, found_early=False)


def test_secondary_only_new_items_from_own_market(monkeypatch):
    svc, registered, delivered = _service(monkeypatch, {"a": "DE", "b": "FR", "c": "DE"})
    svc._primary_max[1] = 100
    parsed = [_listing("101", "a"), _listing("102", "b"), _listing("99", "c")]   # 99 = schon älter als eigene Suche
    asyncio.run(svc._handle_secondary(1, parsed, "fr", "de", 0.0))
    assert delivered == ["101"]                       # FR-Verkäufer aussortiert, alter Artikel ignoriert
    assert parsed[0].found_early and parsed[0].seller_country == "DE"
    assert svc._fan.stats["rejected"] == 1
