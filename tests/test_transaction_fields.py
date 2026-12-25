"""Bestell-Details: Vinted nennt die Felder seit Dezember 2026 anders (user_side, user_msg_thread_id, total_amount_without_tax)."""
from scraper.managed_accounts import AccountManager


class FakeManager(AccountManager):
    def __init__(self, payload):
        super().__init__(session=None)
        self.payload = payload

    async def _call(self, account_id, method, path, **kw):
        return {"transaction": self.payload}


NEW = {"id": 5, "status": 400, "status_title": "Versendet", "user_side": "buyer", "user_msg_thread_id": "1234",
       "buyer": {"id": 1, "login": "ich"}, "seller": {"id": 2, "login": "anna"},
       "total_amount_without_tax": {"amount": "12.50", "currency_code": "EUR"},
       "offer": {"price": {"amount": "10.00", "currency_code": "EUR"}},
       "shipment": {"id": 9, "status": 200, "status_title": "Unterwegs"},
       "order": {"items": [{"id": 3, "title": "Polo", "price": {"amount": "10.00", "currency_code": "EUR"}}]}}


async def test_new_field_names_are_read():
    t = await FakeManager(NEW).transaction(1, 5)
    assert t["is_seller"] is False
    assert t["conversation_id"] == "1234"
    assert t["total"] == {"amount": 12.5, "currency": "EUR"}


async def test_offer_price_as_fallback_and_old_names_still_work():
    p = dict(NEW)
    p.pop("total_amount_without_tax")
    p.pop("user_side")
    p["current_user_side"] = "seller"
    t = await FakeManager(p).transaction(1, 5)
    assert t["total"]["amount"] == 10.0 and t["is_seller"] is True
