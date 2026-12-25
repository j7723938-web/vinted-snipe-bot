"""Ampel für Artikelseiten (scraper/detail_gate.py) + Funktions-Schalter (bot/features.py) + Doppel-Eintrag."""
import asyncio

import pytest

from scraper import detail_gate as dg
from scraper.detail_gate import BACKGROUND, HIT, USER, DetailGate, GateClosed


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture(autouse=True)
def fast_sleep(monkeypatch):
    """asyncio.sleep in der Ampel zählt nur die Uhr weiter."""
    clock = Clock()
    real_sleep = asyncio.sleep

    async def fake_sleep(sec, *a, **k):
        clock.t += max(0.0, sec)
        await real_sleep(0)

    monkeypatch.setattr(dg.asyncio, "sleep", fake_sleep)
    return clock


def gate(clock):
    return DetailGate(clock=clock)


async def test_spacing_between_requests(fast_sleep):
    g = gate(fast_sleep)
    start = fast_sleep.t
    for _ in range(5):
        await g.enter(HIT)
    assert fast_sleep.t - start == pytest.approx(4 * dg.SPACING[HIT])


async def test_pause_rejects_then_waits_when_allowed(fast_sleep):
    g = gate(fast_sleep)
    cooldown = g.blocked("test")
    assert cooldown == dg.FIRST_COOLDOWN_SECONDS
    with pytest.raises(GateClosed):
        await g.enter(HIT)                         # sofort aufgeben (Standard)
    await g.enter(USER, wait_pause=cooldown + 1)   # Knopf darf die Pause abwarten
    assert g.pause_left() == 0


async def test_background_off_after_block_and_slow_mode(fast_sleep):
    g = gate(fast_sleep)
    g.blocked()
    fast_sleep.t += dg.FIRST_COOLDOWN_SECONDS + 1
    with pytest.raises(GateClosed):
        await g.enter(BACKGROUND)
    assert g.slow()
    t0 = fast_sleep.t
    await g.enter(HIT)
    await g.enter(HIT)
    assert fast_sleep.t - t0 == pytest.approx(dg.SPACING[HIT] * dg.SLOW_FACTOR)
    fast_sleep.t += dg.SLOW_FOR_SECONDS + 1
    await g.enter(BACKGROUND)                      # später wieder erlaubt
    assert not g.slow()


async def test_cooldown_escalates_and_resets(fast_sleep):
    g = gate(fast_sleep)
    assert g.blocked() == 90
    g.blocked()                                    # gleichzeitige Meldung derselben Drosselung zählt nicht
    assert g.strikes == 1
    fast_sleep.t += 100
    assert g.blocked() == 180
    fast_sleep.t += 200
    assert g.blocked() == 360
    fast_sleep.t += 400
    assert g.blocked() == 600                      # Obergrenze
    fast_sleep.t += dg.STRIKE_RESET_SECONDS + 700
    assert g.blocked() == 90


async def test_background_yields_to_urgent(fast_sleep):
    g = gate(fast_sleep)
    order = []

    async def go(prio, name):
        await g.enter(prio)
        order.append(name)

    await asyncio.gather(go(HIT, "hit1"), go(HIT, "hit2"), go(BACKGROUND, "bg"), go(USER, "user"))
    assert order[-1] == "bg"


# -- Zwischenspeicher im Client ---------------------------------------------------------

async def test_item_details_cached_and_deduplicated(monkeypatch, fast_sleep):
    from scraper import vinted_client as vc

    calls = []

    async def fake_fetch(session, url, **kw):
        calls.append(url)
        await asyncio.sleep(0)
        return {"description": "x"}

    monkeypatch.setattr(vc, "fetch_item_details", fake_fetch)
    client = vc.VintedClient(session=None)  # type: ignore[arg-type]
    url = "https://www.vinted.de/items/1-a"
    a, b = await asyncio.gather(client.item_details(url), client.item_details(url))
    c = await client.item_details(url + "?ref=x")
    assert a == b == c == {"description": "x"}
    assert len(calls) == 1


async def test_item_details_blocked_pauses_gate(monkeypatch, fast_sleep):
    from scraper import vinted_client as vc

    async def blocked(session, url, **kw):
        raise vc.VintedBlockedError("Artikelseite: HTTP 429")

    monkeypatch.setattr(vc, "fetch_item_details", blocked)
    client = vc.VintedClient(session=None)  # type: ignore[arg-type]
    with pytest.raises(vc.VintedBlockedError):
        await client.item_details("https://www.vinted.de/items/2-b")
    assert client.details_pause_left() > 0
    with pytest.raises(vc.VintedBlockedError):
        await client.item_details("https://www.vinted.de/items/3-c")


# -- Funktions-Schalter --------------------------------------------------------------------

async def test_feature_broken_and_text(monkeypatch):
    from bot import features

    async def no_override(name):
        return False

    monkeypatch.setattr(features, "switched_off", no_override)
    features.mark_ok("gewinn")
    assert await features.unavailable("gewinn") is None
    features.mark_broken("gewinn", "Vinted hat die Seite geändert", minutes=5)
    text = await features.unavailable("gewinn")
    assert "vorübergehend nicht verfügbar" in text and "/gewinn" in text and "geändert" in text
    features.mark_ok("gewinn")
    assert await features.unavailable("gewinn") is None


def test_vinted_failure_text():
    from bot import features
    from bot.client import _vinted_failure_text
    from scraper.account import VintedApiError

    assert "vorübergehend nicht verfügbar" in _vinted_failure_text("favorit", VintedApiError("weg", status=404))
    assert features.broken_reason("favorit") is not None
    features.mark_ok("favorit")
    assert _vinted_failure_text("angebot", VintedApiError("Artikel verkauft", status=422)).startswith("❌")
    assert features.broken_reason("angebot") is None


# -- gleicher Artikel aus zwei Filtern gleichzeitig ---------------------------------------

async def test_get_or_create_listing_race(tmp_path, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from database.models import Base, Listing
    from filters.schemas import ParsedListing
    from scraper.poller import PollerService

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    pl = ParsedListing(vinted_item_id="42", country="de", title="t", url="https://www.vinted.de/items/42",
                       price_amount=10.0, price_currency="EUR")
    async with maker() as db1, maker() as db2:
        a = await PollerService._get_or_create_listing(db1, pl)
        await db1.commit()
        # db2 hat den Artikel vorher nicht gesehen -> simulieren: Suche liefert nichts, Einfügen scheitert
        orig_execute = db2.execute
        calls = {"n": 0}

        async def execute(stmt, *a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                class Empty:
                    def scalar_one_or_none(self):
                        return None
                return Empty()
            return await orig_execute(stmt, *a, **k)

        monkeypatch.setattr(db2, "execute", execute)
        b = await PollerService._get_or_create_listing(db2, pl)
        assert isinstance(b, Listing) and b.id == a.id
    await engine.dispose()
