"""Frische Suche: jede Abfrage mit anderer, gleichwertiger Schreibweise (Vinted-Zwischenspeicher ~120 s)."""
import asyncio

from scraper.fresh_search import CACHE_TTL_SECONDS, FreshRotation, apply_variant, drop_below
from scraper.vinted_client import VintedClient


def test_variant_without_price_from_is_neutral():
    params = [("search_text", "levis"), ("price_to", "15.00"), ("order", "newest_first")]
    out, enforce = apply_variant(params, 37)
    assert ("price_from", "0.37") in out and enforce is None
    assert [p for p in out if p[0] != "price_from"] == params


def test_variant_replaces_tiny_price_from():
    out, enforce = apply_variant([("price_from", "0"), ("price_to", "30")], 5)
    assert [p for p in out if p[0] == "price_from"] == [("price_from", "0.05")] and enforce is None


def test_variant_below_real_minimum_and_filter_back():
    out, enforce = apply_variant([("price_from", "30.0"), ("price_to", "80")], 25)
    assert ("price_from", "29.75") in out and enforce == 30.0
    items = [{"id": 1, "price": {"amount": "29.80"}}, {"id": 2, "price": {"amount": "30.00"}}, {"id": 3, "price": None}]
    assert [i["id"] for i in drop_below(items, enforce)] == [2, 3]
    assert drop_below(items, None) == items


def test_rotation_never_reuses_a_value_while_vinted_still_caches_it():
    rot = FreshRotation(variants=99)
    t, seen = 0.0, {}
    for _ in range(300):            # alle 2 s eine Abfrage (Standard-Abstand)
        v = rot.pick(1, now=t)
        if v in seen:
            assert t - seen[v] > CACHE_TTL_SECONDS
        seen[v] = t
        t += 2.0
    assert rot.stats["reused"] == 0


def test_rotation_falls_back_to_oldest_when_polling_too_fast():
    rot = FreshRotation(variants=3, ttl=100)
    picks = [rot.pick("f", now=float(i)) for i in range(4)]
    assert sorted(picks[:3]) == [1, 2, 3] and picks[3] == picks[0] and rot.stats["reused"] == 1


def test_client_search_uses_variant_and_drops_cheaper_items():
    captured = {}

    class Client(VintedClient):
        def __init__(self):
            super().__init__(session=None)

        async def _ensure_cookies(self, domain, *, force=False):
            return None

        async def _search_api(self, *, domain, country, params, locale_country=None):
            captured["params"] = params
            return [{"id": 5, "price": {"amount": "19.50"}}, {"id": 6, "price": {"amount": "21.00"}}]

    client = Client()
    url = "https://www.vinted.de/catalog?search_text=nike&price_from=20&price_to=50"
    items = asyncio.run(client.search(country="de", search_text="", price_from=None, price_to=None,
                                      source_url=url, fresh_key=7))
    price_from = [v for k, v in captured["params"] if k == "price_from"]
    assert len(price_from) == 1 and 19.0 <= float(price_from[0]) < 20.0
    assert [i["id"] for i in items] == [6]

    asyncio.run(client.search(country="de", search_text="", price_from=None, price_to=None, source_url=url))
    assert [v for k, v in captured["params"] if k == "price_from"] == ["20"]   # ohne fresh_key: unverändert


def test_poller_falls_back_after_repeated_blocks(monkeypatch):
    import time
    from types import SimpleNamespace

    import scraper.poller as poller_mod

    svc = poller_mod.PollerService(SimpleNamespace(fresh=FreshRotation()), SimpleNamespace(is_ready=lambda: True))
    now = time.monotonic()
    svc._fresh_blocks = [now - 600, now - 300]
    svc._fresh_note_block()
    assert svc._fresh_off_until > now + 3000          # 3 Sperren in 30 min -> 1 h normale Suche
    assert asyncio.run(svc._fresh_enabled()) is False
    svc2 = poller_mod.PollerService(SimpleNamespace(fresh=FreshRotation()), SimpleNamespace(is_ready=lambda: True))
    svc2._fresh_note_block()
    svc2._fresh_note_block()                           # gleichzeitige Anfragen zählen nur einmal
    assert len(svc2._fresh_blocks) == 1 and svc2._fresh_off_until == 0.0


def test_min_interval_keeps_every_poll_fresh():
    from scraper.fresh_search import MIN_INTERVAL_SECONDS, VARIANTS

    rot = FreshRotation()
    t = 0.0
    for _ in range(VARIANTS * 3):
        rot.pick("q", now=t)
        t += MIN_INTERVAL_SECONDS
    assert rot.stats["reused"] == 0
