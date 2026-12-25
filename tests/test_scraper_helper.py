"""scraper/scraper.py: Artikel-Helfer ohne Bot-Schutz-Umgehung, kauft/reserviert nie selbst."""
from types import SimpleNamespace

import pytest

from scraper import scraper as sc


class FakeSession:
    def __init__(self, status, text=""):
        self.headers = {}
        self._resp = SimpleNamespace(status_code=status, text=text)

    def get(self, url, timeout=None):
        return self._resp


def test_reserved_and_available():
    html = '<script>{"is_closed":false,"is_reserved":true,"can_buy":false}</script>'
    s = sc.VintedScraper(FakeSession(200, html))
    assert s.is_article_reserved("u") is True
    assert s.is_article_available("u") is False


def test_missing_article_and_block():
    assert sc.VintedScraper(FakeSession(404)).get_article("u") is None
    assert sc.VintedScraper(FakeSession(404)).is_article_reserved("u") is False
    with pytest.raises(RuntimeError):
        sc.VintedScraper(FakeSession(429)).get_article("u")


def test_never_reserves_or_pays_by_itself():
    s = sc.VintedScraper(FakeSession(200, ""))
    with pytest.raises(sc.PurchaseNotPossible):
        s.reserve_article("u")
    with pytest.raises(sc.PurchaseNotPossible):
        s.confirm_purchase("u")
