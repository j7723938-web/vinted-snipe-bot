"""Mehrere Treffer gehen gleichzeitig an Discord (nicht nacheinander)."""
import asyncio
import time
from types import SimpleNamespace

import scraper.poller as poller_mod


def test_multiple_hits_are_sent_in_parallel(monkeypatch):
    class FakeDB:
        async def get(self, _model, _id): return None  # Filter/Benachrichtigung egal
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    monkeypatch.setattr(poller_mod, "session_scope", lambda: FakeDB())

    started = []

    class Notifier:
        is_ready = staticmethod(lambda: True)

        async def send_new_listing(self, listing, sf, db_id):
            started.append(listing.vinted_item_id)
            await asyncio.sleep(0.3)  # so lange wie eine echte Discord-Antwort
            return f"msg{db_id}"

    class Client:
        pass  # keine Detailseiten

    svc = poller_mod.PollerService(Client(), Notifier())

    def listing(item_id, price):
        return SimpleNamespace(vinted_item_id=item_id, published_at=None, url="", seller_id=None,
                               total_price=price, price_amount=price, insight_note=None, image_urls=[],
                               description=None, seller_rating=None, seller_reviews_count=None, seller_login=None,
                               color=None, seller_country=None, seller_photo_url=None, brand=None, title="")

    pending = [(1, 1, listing("teuer", 50.0)), (2, 2, listing("billig", 10.0)),
               (3, 3, listing("mittel", 30.0)), (4, 4, listing("x", 40.0))]

    async def run():
        t = time.perf_counter()
        await svc._deliver(pending, SimpleNamespace(id=1))
        took = time.perf_counter() - t
        await asyncio.gather(*svc._background, return_exceptions=True)
        return took

    took = asyncio.run(run())
    assert took < 0.6, f"4 Treffer brauchten {took:.2f} s - wurden sie nacheinander gesendet?"
    assert started[0] == "billig"  # günstigster Treffer wird zuerst gestartet


def test_same_item_two_filters_same_channel_only_once():
    from types import SimpleNamespace as NS

    class DB:
        async def execute(self, _q): return NS(scalar_one_or_none=lambda: None)

    svc = poller_mod.PollerService(NS(), NS(is_ready=lambda: True))
    f3 = NS(id=3, discord_channel_id="111")
    f4 = NS(id=4, discord_channel_id="111")
    f5 = NS(id=5, discord_channel_id="222")

    async def run():
        return [await svc._already_in_channel(DB(), 1, "999", f) for f in (f3, f4, f5)]

    assert asyncio.run(run()) == [False, True, False]  # Filter 4 doppelt -> nein, anderer Kanal -> ja
