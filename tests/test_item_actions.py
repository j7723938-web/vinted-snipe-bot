"""💸 Angebot / ❤️ Favorit unter Discord-Treffern (scraper/item_actions.py)."""
import asyncio

import pytest

from scraper.account import VintedApiError
from scraper.item_actions import parse_offer_input, send_offer, toggle_favourite


def test_parse_percent():
    assert parse_offer_input("10", 60) == 54.0
    assert parse_offer_input("15 %", 60) == 51.0
    assert parse_offer_input("-20%", 63.7) == 50.96
    assert parse_offer_input("12,5", 80) == 70.0


def test_parse_fixed_price():
    assert parse_offer_input("45€", 60) == 45.0
    assert parse_offer_input("45,50 eur", 60) == 45.5


@pytest.mark.parametrize("bad", ["", "abc", "0", "95", "70€"])
def test_parse_rejects(bad):
    with pytest.raises(ValueError):
        parse_offer_input(bad, 60)


class FakeAccount:
    def __init__(self, fail_layouts=0):
        self.calls, self.fail_layouts = [], fail_layouts

    async def request(self, method, path, *, json_body=None, gateway=False):
        self.calls.append((method, path, json_body, gateway))
        if path == "/messaging/main/inquiries":
            return {"transaction_id": 77, "conversation_id": 5}
        if path.endswith("/offer_requests") and self.fail_layouts:
            self.fail_layouts -= 1
            raise VintedApiError("bad", status=422, payload={"code": 99})
        return {"code": 0}


def test_send_offer_tries_next_layout(monkeypatch):
    monkeypatch.setattr("scraper.buyer.record_structure", lambda *a, **k: None)
    acc = FakeAccount(fail_layouts=1)
    res = asyncio.run(send_offer(acc, "123", "9", 54.0))
    assert res["transaction_id"] == "77" and res["layout"] == "price_object"
    assert acc.calls[0][1:] == ("/messaging/main/inquiries", {"item_ids": ["123"], "receiver_id": "9"}, True)
    assert acc.calls[-1][1] == "/transactions/77/offer_requests"


def test_toggle_favourite():
    acc = FakeAccount()
    asyncio.run(toggle_favourite(acc, "123"))
    assert acc.calls == [("POST", "/user_favourites/toggle", {"type": "item", "user_favourites": [123]}, False)]
