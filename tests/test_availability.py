"""🔄 Verfügbarkeit prüfen (25.11.2026)."""
import asyncio
from types import SimpleNamespace

import pytest

from bot import availability
from bot.embeds import build_view


@pytest.fixture(autouse=True)
def _clean():
    availability._results.clear()
    availability._running.clear()
    availability._owner_cache.clear()
    availability.forget()
    yield
    availability._results.clear()
    availability.forget()


def _listing():
    return SimpleNamespace(seller_id="1", seller_url="https://www.vinted.de/member/1", url="https://www.vinted.de/items/5")


def test_button_only_when_wanted():
    sf = SimpleNamespace(id=3, language="de")
    ids = [getattr(i, "custom_id", None) for i in build_view(_listing(), sf, 9).children]
    assert "check_avail:9" not in ids
    view = build_view(_listing(), sf, 9, show_avail=True)
    btn = next(i for i in view.children if getattr(i, "custom_id", None) == "check_avail:9")
    assert btn.label == "Verfügbarkeit prüfen"
    assert len(view.children) <= 25


def test_visibility_test_phase(monkeypatch):
    async def off(name):
        return True

    monkeypatch.setattr("bot.features.switched_off", off)

    async def owner(bot, uid):
        return uid == "42"

    monkeypatch.setattr("bot.community_commands.is_owner", owner)

    async def run():
        assert await availability.button_visible(None, SimpleNamespace(discord_owner_id=None))   # Dashboard
        assert not await availability.button_visible(object(), SimpleNamespace(discord_owner_id="7"))  # Mitglied
        assert await availability.button_visible(object(), SimpleNamespace(discord_owner_id="42"))  # Besitzer

    asyncio.run(run())


def test_visibility_released(monkeypatch):
    async def on(name):
        return False

    monkeypatch.setattr("bot.features.switched_off", on)
    assert asyncio.run(availability.button_visible(None, SimpleNamespace(discord_owner_id="7")))


def test_fetch_once_for_parallel_clicks():
    calls = []

    class Fake:
        async def item_status(self, item_id, domain, priority, wait_pause):
            calls.append((item_id, domain, priority))
            await asyncio.sleep(0.05)
            return {"status": "active", "price": 20.0, "favourites": 3}

    async def run():
        fake = Fake()
        res = await asyncio.gather(*[availability.fetch(fake, "5", "https://www.vinted.fr/items/5-x")
                                     for _ in range(5)])
        assert all(r[0]["status"] == "active" for r in res)
        await availability.fetch(fake, "5", "https://www.vinted.fr/items/5-x")   # 20 s gemerkt
        return calls

    assert asyncio.run(run()) == [("5", "vinted.fr", "user")]


def test_fetch_error_not_cached():
    class Boom:
        n = 0

        async def item_status(self, *a, **k):
            Boom.n += 1
            raise RuntimeError("weg")

    async def run():
        for _ in range(2):
            with pytest.raises(RuntimeError):
                await availability.fetch(Boom(), "6", "https://www.vinted.de/items/6")

    asyncio.run(run())
    assert Boom.n == 2


def test_texts():
    t = availability.answer_text({"status": "active", "price": 18.0, "favourites": 4}, title="Polo",
                                 url="https://x", old_price=20.0, when=1_700_000_000, shared=True)
    assert "Noch verfügbar" in t and "günstiger" in t and "18,00 €" in t and "für alle" in t
    assert "Verkauft" in availability.answer_text({"status": "sold"}, title="P", url="u", old_price=None)
    assert "Reserviert" in availability.answer_text({"status": "reserved"}, title="P", url="u", old_price=None)
    assert "Nicht mehr online" in availability.answer_text({"status": "deleted"}, title="P", url="u", old_price=None)
    assert "unklar" in availability.answer_text({"status": "unknown"}, title="P", url="u", old_price=None)
    assert availability.footer_line("unknown") is None


def test_footer_line_replaced_not_stacked():
    base = "🟢 Wahrscheinlich echt · 80 % echt\n🔗 Nike Polos"
    one = availability.with_footer_line(base, availability.footer_line("active", 1_700_000_000))
    assert one.startswith("✅ Noch verfügbar · geprüft ") and one.endswith(base)
    two = availability.with_footer_line(one, availability.footer_line("sold", 1_700_000_000))
    assert two.count("geprüft") == 1 and two.startswith("⛔ Verkauft") and "🟢 Wahrscheinlich echt" in two
    assert availability.with_footer_line(None, "⛔ Verkauft · geprüft 10:00 Uhr") == "⛔ Verkauft · geprüft 10:00 Uhr"


def test_feature_known_and_default_off():
    from bot.features import DEFAULT_OFF, FEATURES

    assert "verfuegbar" in FEATURES and "verfuegbar" in DEFAULT_OFF
