"""Filter bearbeitet -> Treffer der neuen Suche nur als gesehen merken (keine Flut)."""


def test_edited_filter_does_not_flood(monkeypatch):
    """Neuer Link im Filter -> Treffer der neuen Suche nur als gesehen merken."""
    import asyncio
    from types import SimpleNamespace
    import scraper.poller as poller_mod

    calls = []

    class FakeDB:
        def __init__(self, f): self.f = f
        async def get(self, _model, _id): return self.f
        async def execute(self, _q):
            return SimpleNamespace(first=lambda: (1,))
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    from datetime import datetime
    f = SimpleNamespace(id=1, is_active=True, last_polled_at=datetime.utcnow(), last_error=None, country="de",
                        price_min=None, price_max=None, sort="newest_first", source_url="https://www.vinted.de/catalog?search_text=a",
                        brands=[], categories=[], sizes=[], conditions=[], colors=[], materials=[], keywords=[],
                        excluded_keywords=[], shipping="any", language="de", last_match_count=0, total_matches=0)
    monkeypatch.setattr(poller_mod, "session_scope", lambda: FakeDB(f))
    monkeypatch.setattr(poller_mod, "parse_items", lambda raw, country: [SimpleNamespace(vinted_item_id="1")])
    monkeypatch.setattr(poller_mod.FilterMatcher, "matches", staticmethod(lambda l, f: True))

    class Client:
        async def search(self, **kw): return [{"id": 1}]

    svc = poller_mod.PollerService.__new__(poller_mod.PollerService)
    poller_mod.PollerService.__init__(svc, Client(), SimpleNamespace(is_ready=lambda: True))

    seen_notify = []
    async def fake_register(db, listing, sf, *, notify, created=None, **_kw):
        seen_notify.append(notify)
    svc._register_match = fake_register

    async def run():
        svc._last_success[1] = asyncio.get_running_loop().time()
        await svc._poll_once(1)
        first = dict(svc._query_sig)
        f.source_url = "https://www.vinted.de/catalog?search_text=b"
        await svc._poll_once(1)
        return first
    first = asyncio.run(run())
    assert first[1][4].endswith("=a")
    assert svc._query_sig[1][4].endswith("=b")
    assert seen_notify == [True, False]
