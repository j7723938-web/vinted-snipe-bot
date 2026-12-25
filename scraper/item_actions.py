"""
Actions on a listing with the clicker's OWN linked Vinted account (/setup),
triggered from the buttons under a Discord hit:

- ❤️ favourite : marks the item as favourite ON VINTED (not in the dashboard).
  POST /api/v2/user_favourites/toggle {"type": "item", "user_favourites": [id]}
  (the web app's toggle call - a second click removes it again).
- 💸 offer     : sends a price offer to the seller (the user typed a percentage).
  Like the web app: open the conversation/transaction for the item
  (POST api.<tld>/messaging/main/inquiries - same as Autobuy, confirmed), then
  POST /api/v2/transactions/<tx>/offer_requests. The request body was not seen
  in the browser yet, so the likely layouts are tried one after the other;
  Vinted's validation answer tells which one it wants. NOT live-tested yet.

Nothing here works around Vinted's bot protection: a 403 is reported as is.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from scraper.account import VintedAccount, VintedApiError

logger = logging.getLogger(__name__)

MIN_PERCENT = 1
MAX_PERCENT = 80


def parse_offer_input(text: str, price: float) -> float:
    """'10' / '10%' / '-10 %' = 10 % below the price; '45€' / '45 eur' = fixed price.
    Returns the offer price (2 decimals). Raises ValueError with a German message."""
    raw = (text or "").strip().lower().replace(",", ".")
    if not raw:
        raise ValueError("Bitte eine Prozentzahl eingeben, z. B. 10")
    fixed = re.fullmatch(r"(\d+(?:\.\d{1,2})?)\s*(€|eur|euro)", raw)
    if fixed:
        value = round(float(fixed.group(1)), 2)
        if value <= 0 or value >= price:
            raise ValueError(f"Der Angebotspreis muss unter {price:.2f} € liegen")
        return value
    pct = re.fullmatch(r"-?\s*(\d+(?:\.\d+)?)\s*%?", raw)
    if not pct:
        raise ValueError("Bitte nur eine Zahl eingeben, z. B. 10 (= 10 % günstiger) oder 45€")
    percent = float(pct.group(1))
    if not MIN_PERCENT <= percent <= MAX_PERCENT:
        raise ValueError(f"Prozent bitte zwischen {MIN_PERCENT} und {MAX_PERCENT}")
    return round(price * (1 - percent / 100), 2)


def _amount(value: float) -> str:
    return f"{value:.2f}"


async def toggle_favourite(account: VintedAccount, vinted_item_id: str) -> Any:
    return await account.request(
        "POST", "/user_favourites/toggle",
        json_body={"type": "item", "user_favourites": [int(vinted_item_id)]},
    )


async def send_offer(account: VintedAccount, vinted_item_id: str, seller_id: str, price: float,
                     currency: str = "EUR") -> dict:
    """Opens the transaction for the item and sends the offer. Returns
    {"transaction_id", "conversation_id", "layout"}."""
    from scraper.buyer import record_structure

    inquiry = await account.request(
        "POST", "/messaging/main/inquiries",
        json_body={"item_ids": [str(vinted_item_id)], "receiver_id": str(seller_id)},
        gateway=True,
    )
    tx = inquiry.get("transaction_id") if isinstance(inquiry, dict) else None
    conv = inquiry.get("conversation_id") if isinstance(inquiry, dict) else None
    if not tx:
        raise VintedApiError("Vinted hat keine Transaktion erstellt (Artikel schon verkauft/reserviert "
                             "oder eigener Artikel?)", payload=inquiry)
    amount = _amount(price)
    bodies = [
        ("offer_request", {"offer_request": {"price": amount, "currency": currency}}),
        ("price_object", {"price": {"amount": amount, "currency_code": currency}}),
        ("flat", {"price": amount, "currency": currency}),
    ]
    last: VintedApiError | None = None
    for layout, body in bodies:
        try:
            payload = await account.request("POST", f"/transactions/{int(tx)}/offer_requests", json_body=body)
            record_structure("buyer_offer_request", payload)
            logger.info("Angebot %s %s für Artikel %s gesendet (Form %s)", amount, currency, vinted_item_id, layout)
            return {"transaction_id": str(tx), "conversation_id": str(conv) if conv else None, "layout": layout}
        except VintedApiError as exc:
            last = exc
            record_structure(f"buyer_offer_error_{layout}", exc.payload)
            if exc.status not in (400, 422):
                raise
    raise last or VintedApiError("Angebot konnte nicht gesendet werden")
