"""
Normalizes a raw Vinted catalog item into `filters.schemas.ParsedListing`.

Primary input is the svc-catalogue shape (Nov 2026)::

    {"id": 1, "title": "...", "url": "https://www.vinted.de/items/1-...",
     "price": {"amount": "15.00", "currency_code": "EUR"},
     "service_fee": {...}, "total_item_price": {...},
     "photo": {"url": ...}, "photos": [{"url": ...}],
     "user": {"id": 1, "login": "name"},
     "item_box": {"first_line": "Nike", "second_line": "35 · Sehr gut",
                  "accessibility_label": "..., Marke: Nike, Zustand: Sehr gut, Größe: 35, ..."}}

Brand, size and condition only exist inside ``item_box`` there. The older
flat keys (brand_title, size_title, status ...) are still accepted. Every
extraction is defensive: a malformed item is logged and skipped.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from filters.schemas import ParsedListing
from filters.vinted_url import COUNTRY_DOMAINS

logger = logging.getLogger("scraper.parser")

_SIZE_LABELS = ("Größe", "Size", "Taille", "Taglia", "Talla", "Rozmiar", "Maat", "Velikost", "Tamanho", "Storlek", "Størrelse", "Koko", "Méret", "Mărime")
_SIZE_LABEL_RE = re.compile(r"(?:%s):\s*([^,]+)" % "|".join(_SIZE_LABELS))


def _first(d: dict, *keys: str) -> Any:
    for key in keys:
        if key in d and d[key] not in (None, ""):
            return d[key]
    return None


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _money(value: Any) -> tuple[float | None, str | None]:
    if isinstance(value, dict):
        return _to_float(value.get("amount")), value.get("currency_code") or value.get("currencyCode")
    return _to_float(value), None


def _extract_price(item: dict) -> tuple[float | None, str]:
    amount, currency = _money(item.get("price"))
    if amount is None:
        amount, currency = _money(item.get("total_item_price"))
    return amount, str(currency or item.get("currency") or "EUR")


def _extract_images(item: dict, limit: int = 4) -> list[str]:
    urls: list[str] = []
    for photo in item.get("photos") or []:
        url = photo.get("url") if isinstance(photo, dict) else None
        if url and url not in urls:
            urls.append(url)
    if not urls:
        photo = item.get("photo")
        if isinstance(photo, dict) and photo.get("url"):
            urls.append(photo["url"])
    return urls[:limit]


def _extract_published_at(item: dict) -> datetime | None:
    ts = _first(item, "created_at_ts", "updated_at_ts")
    if ts is None:
        photo = item.get("photo")
        if isinstance(photo, dict) and isinstance(photo.get("high_resolution"), dict):
            ts = photo["high_resolution"].get("timestamp")
    if ts is not None:
        try:
            return datetime.fromtimestamp(float(ts), tz=timezone.utc)
        except (TypeError, ValueError, OSError):
            pass
    raw = _first(item, "created_at", "updated_at")
    if isinstance(raw, str):
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            pass
    return None


_BRAND_LABEL_RE = re.compile(r"\b(?:marke|brand|marque|marca|merk|marka|značka)\s*:", re.I)


def brand_from_box(box: dict, title: str) -> str | None:
    """Marke aus item_box.first_line. 24.11.: Artikel OHNE Marke haben dort den Titel stehen -> dann nur
    übernehmen, wenn das Vorlese-Label „Marke: …“ sie bestätigt (Titel kann auch nur „Polo Ralph Lauren“ sein)."""
    first = str(box.get("first_line") or "").strip()
    if not first:
        return None
    if first.lower() != str(title or "").strip().lower():
        return first
    return first if _BRAND_LABEL_RE.search(str(box.get("accessibility_label") or "")) else None


def _split_item_box(item: dict) -> tuple[str | None, str | None, str | None]:
    """Returns (brand, size, condition) from ``item_box``.

    second_line is "<size> · <condition>" or just one of the two. Which one
    it is when alone is decided via the accessibility label ("Größe: 35").
    """
    box = item.get("item_box")
    if not isinstance(box, dict):
        return None, None, None
    brand = brand_from_box(box, item.get("title") or "")
    label = str(box.get("accessibility_label") or "")
    parts = [p.strip() for p in str(box.get("second_line") or "").split("·") if p.strip()]

    size = condition = None
    if len(parts) >= 2:
        size, condition = " · ".join(parts[:-1]), parts[-1]
    elif len(parts) == 1:
        m = _SIZE_LABEL_RE.search(label)
        if m and m.group(1).strip() == parts[0]:
            size = parts[0]
        else:
            condition = parts[0]
    return brand, size, condition


def _seller_url(user_id: Any, country: str) -> str | None:
    if user_id is None:
        return None
    domain = COUNTRY_DOMAINS.get((country or "").lower(), "vinted.de")
    return f"https://www.{domain}/member/{user_id}"


def _extract_seller(item: dict, country: str) -> dict[str, Any]:
    user = item.get("user")
    if not isinstance(user, dict):
        return {}
    return {
        "seller_id": str(user["id"]) if user.get("id") is not None else None,
        "seller_login": user.get("login"),
        "seller_rating": _to_float(_first(user, "feedback_reputation", "positive_feedback_percent", "rating")),
        "seller_reviews_count": _first(user, "feedback_count", "reviews_count"),
        "seller_url": user.get("profile_url") or _seller_url(user.get("id"), country),
    }


def parse_item(raw_item: dict, *, country: str) -> ParsedListing | None:
    """Returns None (and logs) if the item is missing fields we cannot do without."""
    try:
        item_id = raw_item.get("id")
        if item_id is None:
            logger.warning("Skipping raw item with no id: %r", str(raw_item)[:200])
            return None

        price_amount, currency = _extract_price(raw_item)
        service_fee, _ = _money(raw_item.get("service_fee"))
        total_price, _ = _money(raw_item.get("total_item_price"))
        box_brand, box_size, box_condition = _split_item_box(raw_item)

        brand = _first(raw_item, "brand_title") or box_brand
        if isinstance(raw_item.get("brand"), str) and not brand:
            brand = raw_item["brand"]

        return ParsedListing(
            vinted_item_id=str(item_id),
            country=country,
            title=str(raw_item.get("title") or "").strip(),
            url=str(raw_item.get("url") or ""),
            price_amount=price_amount,
            price_currency=currency,
            service_fee=service_fee,
            total_price=total_price,
            brand=brand,
            category=_first(raw_item, "catalog_title", "category"),
            size=_first(raw_item, "size_title") or box_size,
            condition=_first(raw_item, "status") if isinstance(raw_item.get("status"), str) else box_condition,
            color=_first(raw_item, "color1", "color_title"),
            material=raw_item.get("material_title"),
            description=str(raw_item.get("description") or ""),
            shipping_price=None,  # not part of the catalog response
            domestic_shipping=None,
            image_urls=_extract_images(raw_item),
            published_at=_extract_published_at(raw_item),
            **_extract_seller(raw_item, country),
        )
    except Exception:
        logger.exception("Failed to parse Vinted item, skipping: %r", raw_item.get("id"))
        return None


def parse_items(raw_items: list[dict], *, country: str) -> list[ParsedListing]:
    parsed = [parse_item(raw, country=country) for raw in raw_items]
    return [p for p in parsed if p is not None]
