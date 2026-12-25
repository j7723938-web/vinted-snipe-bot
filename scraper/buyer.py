"""
Autobuy / Schnellkauf on the Discord user's own linked Vinted account.

Mirrors what the "Kaufen" button on vinted.de does (Vinted web bundle, Nov 2026):

  1. POST https://api.vinted.<tld>/messaging/main/inquiries   (new API host, no /api/v2)
        {"item_ids": ["<item_id>"], "receiver_id": <seller_id>}   -> transaction_id
  2. POST /api/v2/purchases/checkout/build
        {"purchase_items": [{"id": <transaction_id>, "type": "transaction"}]} -> checkout.id
  3. (optional) PUT /api/v2/purchases/<checkout.id>/checkout
        {"components": {"shipping_pickup_options": {"pickup_type": ..},
                        "shipping_pickup_details": {"rate_uuid": .., "point_code": .., "point_uuid": ..}}}
     -> selects the user's saved pickup point for the seller's country
  4. Payment link: /checkout?purchase_id=<checkout.id>&order_id=<transaction_id>&order_type=transaction

**The payment itself is always confirmed by the user on Vinted** (DM with
"Zahlung bestätigen" button). No money moves without that.

The exact JSON layout of the checkout response is not publicly documented
and could not be inspected without a logged-in account. Extraction of
carrier / payment method / pickup points is therefore heuristic. The *key
structure* (no values!) of each new response layout is written to
/app/data/checkout_structure.json so it can be refined later.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from config import get_settings
from config.runtime import get_override
from database.models import PurchaseAttempt
from database.session import session_scope
from scraper.account import AccountRegistry, VintedAccount, VintedApiError, VintedAuthError

logger = logging.getLogger("scraper.buyer")

DEFAULT_DAILY_LIMIT = 5
STRUCTURE_FILE = Path(get_settings().database_url.split("///")[-1]).parent / "checkout_structure.json"

@dataclass
class CheckoutResult:
    ok: bool
    checkout_url: str | None = None
    checkout_id: str | None = None
    transaction_id: str | None = None
    total: str | None = None
    carrier: str | None = None
    shipping_price: str | None = None
    payment_method: str | None = None
    pickup_point: str | None = None
    account_login: str | None = None
    error: str | None = None
    attempt_id: int | None = None
    pickup_candidates: list[dict] = field(default_factory=list)
    # True when Vinted's bot protection blocked opening the checkout via API:
    # the purchase request exists, checkout_url then points to the seller chat
    # where the "Kaufen" button opens the checkout in the user's own browser.
    via_chat: bool = False


# --------------------------------------------------------------------------
# Heuristic readers for the (undocumented) checkout JSON
# --------------------------------------------------------------------------

def _money(value: Any) -> str | None:
    if isinstance(value, dict) and value.get("amount") not in (None, ""):
        cur = value.get("currency_code") or value.get("currencyCode") or ""
        return f"{value['amount']} {cur}".strip()
    return None


def _walk(node: Any, path: tuple = ()):
    yield path, node
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _walk(v, path + (str(k),))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _walk(v, path + (str(i),))


def _find_money(payload: Any, keys: tuple[str, ...]) -> str | None:
    for _path, node in _walk(payload):
        if isinstance(node, dict):
            for key in keys:
                text = _money(node.get(key))
                if text:
                    return text
    return None


def _title(node: Any) -> str | None:
    if isinstance(node, str) and node.strip():
        return node.strip()
    if isinstance(node, dict):
        for key in ("title", "name", "carrier_name", "display_name", "label", "code"):
            v = node.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return None


def summarize_checkout(payload: Any) -> dict[str, str | None]:
    """Total, carrier, shipping price, payment method, selected pickup point."""
    out: dict[str, str | None] = {
        "total": _find_money(payload, ("total_price", "total", "amount_to_pay", "total_amount", "checkout_total")),
        "carrier": None, "shipping_price": None, "payment_method": None, "pickup_point": None,
    }
    for path, node in _walk(payload):
        if not isinstance(node, dict):
            continue
        last = path[-1] if path else ""
        if out["carrier"] is None and ("carrier" in last or last in ("shipping", "shipment", "selected_rate")):
            carrier = _title(node.get("carrier")) or _title(node)
            if carrier and not carrier.isdigit():
                out["carrier"] = carrier
                out["shipping_price"] = out["shipping_price"] or _find_money(node, ("price", "shipping_price", "amount"))
        if out["payment_method"] is None and "payment_method" in last:
            out["payment_method"] = _title(node.get("payment_method")) or _title(node)
        if out["pickup_point"] is None and ("selected_point" in last or last in ("pickup_point", "shipping_pickup_details")):
            point = _point_from_dict(node)
            if point:
                out["pickup_point"] = point["label"]
    return out


_CODE_KEYS = ("point_code", "code", "pickup_point_code")
_UUID_KEYS = ("point_uuid", "uuid")
_ADDRESS_KEYS = ("address", "address_line", "street", "city", "postal_code", "zip", "zip_code", "line1")


def _point_from_dict(d: dict, inherited: dict | None = None) -> dict | None:
    if not isinstance(d, dict):
        return None
    code = next((d[k] for k in _CODE_KEYS if isinstance(d.get(k), (str, int)) and str(d.get(k))), None)
    name = _title(d)
    has_address = any(k in d for k in _ADDRESS_KEYS)
    if code is None or not name or not has_address:
        return None
    addr = d.get("address") if isinstance(d.get("address"), dict) else d
    parts = [addr.get(k) for k in ("street", "address_line", "line1", "address") if isinstance(addr.get(k), str)]
    city = " ".join(str(addr.get(k)) for k in ("postal_code", "zip", "zip_code", "city") if addr.get(k))
    address = ", ".join([p for p in parts if p] + ([city] if city else []))
    inherited = inherited or {}
    distance = d.get("distance") or d.get("distance_in_meters")
    point = {
        "name": name,
        "address": address,
        "point_code": str(code),
        "point_uuid": next((str(d[k]) for k in _UUID_KEYS if d.get(k)), None),
        "rate_uuid": d.get("rate_uuid") or inherited.get("rate_uuid"),
        "pickup_type": d.get("pickup_type") or inherited.get("pickup_type"),
        "carrier": _title(d.get("carrier")) or inherited.get("carrier"),
        "distance": distance,
    }
    point["label"] = f"{name}" + (f", {address}" if address else "")
    return point


def find_pickup_points(payload: Any, limit: int = 25) -> list[dict]:
    """All pickup-point-like objects in the checkout JSON (deduplicated)."""
    found: dict[str, dict] = {}

    def visit(node: Any, inherited: dict) -> None:
        if isinstance(node, dict):
            ctx = dict(inherited)
            if node.get("rate_uuid"):
                ctx["rate_uuid"] = node["rate_uuid"]
            if node.get("pickup_type") is not None:
                ctx["pickup_type"] = node["pickup_type"]
            if node.get("carrier") is not None:
                ctx["carrier"] = _title(node["carrier"])
            point = _point_from_dict(node, ctx)
            if point:
                found.setdefault(point["point_code"], point)
            for v in node.values():
                visit(v, ctx)
        elif isinstance(node, list):
            for v in node:
                visit(v, inherited)

    visit(payload, {})
    points = list(found.values())
    points.sort(key=lambda p: float(p["distance"]) if isinstance(p.get("distance"), (int, float)) else 1e12)
    return points[:limit]


def _skeleton(node: Any, depth: int = 0) -> Any:
    """Key structure only - no values (no names, addresses, tokens)."""
    if depth > 12:
        return "…"
    if isinstance(node, dict):
        return {k: _skeleton(v, depth + 1) for k, v in node.items()}
    if isinstance(node, list):
        return [_skeleton(node[0], depth + 1)] if node else []
    return type(node).__name__


def record_structure(label: str, payload: Any) -> None:
    try:
        data = json.loads(STRUCTURE_FILE.read_text()) if STRUCTURE_FILE.exists() else {}
        data[label] = _skeleton(payload)
        STRUCTURE_FILE.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    except Exception:
        logger.debug("checkout structure not recorded", exc_info=True)


# --------------------------------------------------------------------------
# Service
# --------------------------------------------------------------------------

class BuyerService:
    def __init__(self, registry: AccountRegistry) -> None:
        self.registry = registry
        self._in_flight: set[tuple[str, str]] = set()
        self._lock = asyncio.Lock()

    async def daily_limit(self) -> int:
        raw = await get_override("autobuy_daily_limit")
        try:
            return max(0, int(raw)) if raw not in (None, "") else DEFAULT_DAILY_LIMIT
        except ValueError:
            return DEFAULT_DAILY_LIMIT

    async def _auto_count_last_24h(self, discord_user_id: str) -> int:
        since = datetime.utcnow() - timedelta(hours=24)
        async with session_scope() as db:
            result = await db.execute(
                select(func.count(PurchaseAttempt.id)).where(
                    PurchaseAttempt.mode == "auto", PurchaseAttempt.status == "ready",
                    PurchaseAttempt.requested_by == discord_user_id, PurchaseAttempt.created_at >= since,
                )
            )
            return int(result.scalar_one() or 0)

    async def _already_prepared(self, vinted_item_id: str, discord_user_id: str) -> PurchaseAttempt | None:
        async with session_scope() as db:
            result = await db.execute(
                select(PurchaseAttempt).where(
                    PurchaseAttempt.vinted_item_id == vinted_item_id, PurchaseAttempt.status == "ready",
                    PurchaseAttempt.requested_by == discord_user_id,
                ).order_by(PurchaseAttempt.id.desc())
            )
            return result.scalars().first()

    @staticmethod
    async def _start_checkout(
        account: VintedAccount, vinted_item_id: str, seller_id: str,
    ) -> tuple[str, str | None, Any, str | None]:
        """Returns (transaction_id, checkout_id, build_payload, conversation_id).
        checkout_id/payload are None if Vinted's bot protection (HTTP 403,
        captcha) blocked the checkout build - that step is NOT worked around."""
        inquiry = await account.request(
            "POST", "/messaging/main/inquiries",
            json_body={"item_ids": [str(vinted_item_id)], "receiver_id": str(seller_id)},
            gateway=True,
        )
        transaction_id = inquiry.get("transaction_id") if isinstance(inquiry, dict) else None
        conversation_id = inquiry.get("conversation_id") if isinstance(inquiry, dict) else None
        conversation_id = str(conversation_id) if conversation_id else None
        if not transaction_id:
            raise VintedApiError(
                "Vinted hat keine Transaktion erstellt (Artikel schon verkauft/reserviert oder eigener Artikel?)",
                payload=inquiry,
            )
        try:
            build = await account.request(
                "POST", "/purchases/checkout/build",
                json_body={"purchase_items": [{"id": int(transaction_id), "type": "transaction"}]},
            )
        except VintedApiError as exc:
            if exc.status != 403:
                raise
            logger.info("Kasse für Transaktion %s vom Vinted-Bot-Schutz blockiert - Kauf läuft über den Chat",
                        transaction_id)
            return str(transaction_id), None, None, conversation_id
        checkout_id = (build.get("checkout") or {}).get("id") if isinstance(build, dict) else None
        if not checkout_id:
            raise VintedApiError("Vinted hat keine Kasse geöffnet (Antwort ohne checkout.id)", payload=build)
        record_structure("checkout_build", build)
        return str(transaction_id), str(checkout_id), build, conversation_id

    @staticmethod
    async def _select_pickup(account: VintedAccount, checkout_id: str, point: dict) -> Any:
        components: dict[str, Any] = {
            "shipping_pickup_details": {
                k: point.get(k) for k in ("rate_uuid", "point_code", "point_uuid") if point.get(k) is not None
            },
        }
        if point.get("pickup_type") is not None:
            components["shipping_pickup_options"] = {"pickup_type": point["pickup_type"]}
        updated = await account.request("PUT", f"/purchases/{checkout_id}/checkout", json_body={"components": components})
        record_structure("checkout_update", updated)
        return updated

    async def prepare_checkout(
        self, *, discord_user_id: str, vinted_item_id: str, seller_id: str | None, mode: str,
        seller_country: "str | asyncio.Task | None" = None, listing_id: int | None = None, filter_id: int | None = None,
        price_amount: float | None = None,
    ) -> CheckoutResult:
        discord_user_id = str(discord_user_id)
        account = await self.registry.get(discord_user_id)
        if account is None:
            return CheckoutResult(False, error="Kein Vinted-Konto verknüpft - nutze in Discord **/setup**.")
        if not seller_id:
            return CheckoutResult(False, error="Verkäufer-ID fehlt - bitte direkt auf Vinted kaufen.")

        existing = await self._already_prepared(vinted_item_id, discord_user_id)
        if existing and existing.checkout_url:
            again = CheckoutResult(True, checkout_url=existing.checkout_url, transaction_id=existing.transaction_id,
                                   attempt_id=existing.id, account_login=account.status().get("login"))
            if "/checkout?" not in existing.checkout_url:
                again.via_chat = True
            return again

        key = (discord_user_id, vinted_item_id)
        async with self._lock:
            if key in self._in_flight:
                return CheckoutResult(False, error="Wird gerade schon vorbereitet ...")
            if mode == "auto":
                limit = await self.daily_limit()
                if await self._auto_count_last_24h(discord_user_id) >= limit:
                    return CheckoutResult(False, error=f"Autobuy-Tageslimit ({limit}) erreicht.")
            self._in_flight.add(key)

        async with session_scope() as db:
            attempt = PurchaseAttempt(
                vinted_item_id=vinted_item_id, listing_id=listing_id, filter_id=filter_id, mode=mode,
                status="pending", price_amount=price_amount, requested_by=discord_user_id,
            )
            db.add(attempt)
            await db.flush()
            attempt_id = attempt.id

        result = CheckoutResult(False, attempt_id=attempt_id, account_login=account.status().get("login"))
        try:
            transaction_id, checkout_id, payload, conversation_id = await self._start_checkout(
                account, vinted_item_id, seller_id)
            result.ok, result.transaction_id, result.checkout_id = True, transaction_id, checkout_id
            if checkout_id is None:
                result.via_chat = True
                if isinstance(seller_country, asyncio.Task):
                    seller_country.cancel()  # pickup point is chosen on Vinted in this case
                result.checkout_url = (
                    f"https://www.{account.domain}/inbox/{conversation_id}" if conversation_id
                    else f"https://www.{account.domain}/items/{vinted_item_id}"
                )
                logger.info("Kauf-Anfrage angelegt für Artikel %s (%s, Discord %s) - Kasse über Chat",
                            vinted_item_id, mode, discord_user_id)
            else:
                result.checkout_url = (
                    f"https://www.{account.domain}/checkout?purchase_id={checkout_id}"
                    f"&order_id={transaction_id}&order_type=transaction"
                )
                result.pickup_candidates = find_pickup_points(payload)

                if isinstance(seller_country, asyncio.Task):
                    try:
                        seller_country = await asyncio.wait_for(seller_country, timeout=6)
                    except Exception:
                        seller_country = None
                saved = (await self.registry.pickup_points(discord_user_id)).get((seller_country or "").upper())
                if saved:
                    try:
                        payload = await self._select_pickup(account, checkout_id, saved) or payload
                        result.pickup_point = saved.get("label")
                    except (VintedApiError, VintedAuthError) as exc:
                        logger.info("Gespeicherte Abholstelle nicht übernommen: %s", exc)

                summary = summarize_checkout(payload)
                result.total = summary["total"]
                result.carrier = summary["carrier"]
                result.shipping_price = summary["shipping_price"]
                result.payment_method = summary["payment_method"]
                result.pickup_point = result.pickup_point or summary["pickup_point"]
                logger.info("Kasse vorbereitet für Artikel %s (%s, Discord %s)", vinted_item_id, mode, discord_user_id)
        except (VintedAuthError, VintedApiError) as exc:
            result.error = str(exc)
            logger.warning("Kauf-Vorbereitung für Artikel %s fehlgeschlagen: %s", vinted_item_id, exc)
        except Exception as exc:
            result.error = f"{type(exc).__name__}: {exc}"
            logger.exception("Kauf-Vorbereitung für Artikel %s fehlgeschlagen", vinted_item_id)
        finally:
            self._in_flight.discard(key)

        async with session_scope() as db:
            attempt = await db.get(PurchaseAttempt, attempt_id)
            if attempt is not None:
                attempt.status = "ready" if result.ok else "failed"
                attempt.transaction_id = result.transaction_id
                attempt.checkout_url = result.checkout_url
                attempt.error = (result.error or None) and result.error[:1000]
        return result

    async def probe_pickup_points(self, *, discord_user_id: str, vinted_item_id: str, seller_id: str) -> tuple[list[dict], str | None]:
        """Probe checkout ("Test-Kasse") on an item the user picked, to list the
        pickup points Vinted offers for that seller's country. Nothing is
        bought. Returns (points, checkout_url)."""
        account = await self.registry.get(discord_user_id)
        if account is None:
            raise VintedAuthError("Kein Vinted-Konto verknüpft - erst /setup ausführen.")
        transaction_id, checkout_id, payload, _conv = await self._start_checkout(account, vinted_item_id, seller_id)
        if checkout_id is None:
            raise VintedApiError(
                "Vinted blockiert das Öffnen der Kasse über den Bot (Captcha/Bot-Schutz). Abholstellen bitte "
                "direkt beim Bezahlen auf Vinted wählen - Autobuy funktioniert trotzdem (Kauf über den Chat).",
                status=403,
            )
        points = find_pickup_points(payload)
        if not points:
            # The web app refreshes the checkout with an empty component update.
            try:
                refreshed = await account.request("PUT", f"/purchases/{checkout_id}/checkout", json_body={"components": []})
                record_structure("checkout_refresh", refreshed)
                points = find_pickup_points(refreshed)
            except (VintedApiError, VintedAuthError) as exc:
                logger.info("Checkout-Aktualisierung fehlgeschlagen: %s", exc)
        url = (f"https://www.{account.domain}/checkout?purchase_id={checkout_id}"
               f"&order_id={transaction_id}&order_type=transaction")
        return points, url