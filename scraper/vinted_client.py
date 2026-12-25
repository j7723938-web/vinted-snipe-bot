"""
Async client for Vinted's public catalogue search.

Stand November 2026 (siehe docs/SCRAPING_NOTES.md):

* The old JSON route ``www.vinted.<tld>/api/v2/catalog/items`` is gone
  (403/404). Vinted's own web app now calls
  ``api.vinted.<tld>/svc-catalogue/items`` with ``Locale`` + ``X-Anon-Id``
  headers. Filters are sent as ``attribute_ids[brand]=53,14``,
  ``attribute_ids[catalog]=1231`` ... (the old ``brand_ids[]`` names are
  silently ignored there).
* Fallback: the public ``/catalog`` HTML page, whose embedded Next.js
  payload contains ``"items":{"items":[{"id":..,"productItem":{..}}]}``.

This client deliberately does NOT try to defeat bot detection - no TLS
fingerprint impersonation with proxy rotation and CAPTCHA solving. Optimized for speed.
browser headers, a shared cookie jar and a conservative poll interval.
If Vinted answers 403/429, that means: slow down.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import OrderedDict, deque
from urllib.parse import parse_qsl, urlsplit

import aiohttp

try:  # orjson parses the catalogue JSON several times faster than json
    import orjson as _orjson

    _json_loads = _orjson.loads
except ImportError:  # pragma: no cover
    _json_loads = json.loads

from config import get_settings
from filters.vinted_url import COUNTRY_DOMAINS
from scraper.detail_gate import BACKGROUND, HIT, USER, DetailGate, GateClosed  # noqa: F401 - USER für Aufrufer
from scraper.fresh_search import FreshRotation, apply_variant, drop_below
from scraper.parser import brand_from_box

logger = logging.getLogger("scraper.vinted_client")

CURRENCY_BY_COUNTRY: dict[str, str] = {
    "de": "EUR", "at": "EUR", "fr": "EUR", "be": "EUR", "nl": "EUR", "es": "EUR",
    "it": "EUR", "pt": "EUR", "sk": "EUR", "lt": "EUR", "lv": "EUR", "ee": "EUR", "fi": "EUR",
    "pl": "PLN", "cz": "CZK", "se": "SEK", "dk": "DKK", "ro": "RON", "hu": "HUF",
    "gb": "GBP", "uk": "GBP", "us": "USD",
}
LOCALE_BY_COUNTRY: dict[str, str] = {
    "de": "de-DE", "at": "de-AT", "fr": "fr-FR", "be": "fr-BE", "nl": "nl-NL", "es": "es-ES",
    "it": "it-IT", "pt": "pt-PT", "sk": "sk-SK", "lt": "lt-LT", "lv": "lv-LV", "ee": "et-EE",
    "fi": "fi-FI", "pl": "pl-PL", "cz": "cs-CZ", "se": "sv-SE", "dk": "da-DK", "ro": "ro-RO",
    "hu": "hu-HU", "gb": "en-GB", "uk": "en-GB", "us": "en-US",
}

DEFAULT_DOMAIN = "vinted.de"

# The anonymous Vinted session (cookies + anon_id) goes stale after a while;
# Vinted then answers every API call with 401 and serves an empty catalog page.
# Rebuild it from scratch regularly and whenever that happens.
SESSION_MAX_AGE_SECONDS = 6 * 3600
# After a 429 on item/profile pages, leave them alone for a while so the
# rate limit doesn't spill over to the (more important) search.
DETAILS_COOLDOWN_SECONDS = 120  # alt - Pausen steuert jetzt scraper/detail_gate.py
ITEM_CACHE_SECONDS = 600        # Artikelseite 10 min merken (Poller, Radar und 🔎 brauchen dieselbe)
# Vinted item ids are handed out in ascending order (~400k per hour, Nov 2026).
# A listing whose id is far below the newest id we have seen is an old item
# that was pushed up / re-sorted - not a new upload. 3M ≈ 6-10 hours.
STALE_ID_GAP = 3_000_000
# 24.11. (Nachtschicht): "Neueste zuerst" sortiert nach letzter AKTIVIERUNG - hochgeschobene, reaktivierte
# oder im Preis geänderte alte Artikel rutschen nach oben (gemessen: bis 29 Tage alt, ~13 % aller Treffer
# waren > 15 min alt). Vinted vergibt je nach Tageszeit 2.500-20.000 Nummern/min, darum schätzt die
# Nummern-Uhr (IdClock) das Alter aus der gemessenen Vergaberate. Älter als das -> kein neuer Artikel.
STALE_MAX_MINUTES = 30.0
IDS_PER_DAY = 14_300_000

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)
HTML_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}
BROWSER_HEADERS = HTML_HEADERS  # used for the cookie bootstrap

# Query keys of a pasted /catalog link that are NOT search filters.
_IGNORED_URL_KEYS = {"order", "page", "time", "per_page", "search_id", "disabled_personalization", "currency"}
_HTML_DROP_KEYS = {"order", "page", "time", "search_id"}

_NEXT_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[\d+,\s*("(?:[^"\\]|\\.)*")\s*\]\)')
_NEXT_PUSH_START_RE = re.compile(r'self\.__next_f\.push\(\[\d+,\s*')
_JSON_DECODER = json.JSONDecoder()


def next_push_chunks(html: str) -> list[str]:
    """Die Text-Stücke aus ``self.__next_f.push([1,"..."])`` einer Vinted-Seite.
    Gleiches Ergebnis wie ``_NEXT_PUSH_RE``, aber ~100x schneller: der Regex brauchte
    für eine 1,7-MB-Artikelseite ~260 ms (und blockierte so lange Suche + Discord)."""
    chunks: list[str] = []
    pos = 0
    while True:
        m = _NEXT_PUSH_START_RE.search(html, pos)
        if m is None:
            return chunks
        pos = m.end()
        if not html.startswith('"', pos):
            continue
        try:
            value, end = _JSON_DECODER.raw_decode(html, pos)
        except ValueError:
            continue
        if isinstance(value, str) and html[end:end + 16].lstrip().startswith("])"):
            chunks.append(value)
            pos = end
_ITEMS_BLOCK_RE = re.compile(r'"items"\s*:\s*\{\s*"items"\s*:\s*\[')
_LEGACY_STORE_RE = re.compile(
    r'<script[^>]+data-js-react-on-rails-store="MainStore"[^>]*>(.*?)</script>', re.DOTALL,
)


class VintedBlockedError(RuntimeError):
    """Raised when Vinted's bot protection blocks the request."""


def resolve_domain(country_code: str) -> str:
    return COUNTRY_DOMAINS.get((country_code or "").lower(), DEFAULT_DOMAIN)


def resolve_currency(country_code: str) -> str:
    return CURRENCY_BY_COUNTRY.get((country_code or "").lower(), "EUR")


def resolve_locale(country_code: str) -> str:
    return LOCALE_BY_COUNTRY.get((country_code or "").lower(), "de-DE")


# --------------------------------------------------------------------------
# Query building
# --------------------------------------------------------------------------

def catalog_params_from_url(source_url: str) -> tuple[list[tuple[str, str]], dict[str, list[str]]]:
    """Splits the query string of a pasted /catalog link into plain params
    (search_text, price_from, ...) and attribute filters.

    ``brand_ids[]=53&brand_ids[]=14`` -> attributes {"brand": ["53", "14"]}
    ``catalog[]=1231``                 -> attributes {"catalog": ["1231"]}
    A category path like ``/catalog/1231-men-shoes`` also yields catalog 1231.
    """
    parts = urlsplit(source_url)
    plain: list[tuple[str, str]] = []
    attributes: dict[str, list[str]] = {}

    path_match = re.match(r"^/catalog/(\d+)", parts.path or "")
    if path_match:
        attributes.setdefault("catalog", []).append(path_match.group(1))

    for key, value in parse_qsl(parts.query, keep_blank_values=False):
        if key in _IGNORED_URL_KEYS:
            continue
        base = key[:-2] if key.endswith("[]") else key
        if base == "catalog" or base.endswith("_ids"):
            name = "catalog" if base == "catalog" else base[: -len("_ids")]
            for v in value.split(","):
                v = v.strip()
                if v and v not in attributes.setdefault(name, []):
                    attributes[name].append(v)
        else:
            plain.append((base, value))
    return plain, attributes


def build_api_params(
    *, plain: list[tuple[str, str]], attributes: dict[str, list[str]],
    currency: str, per_page: int = 48,
) -> list[tuple[str, str]]:
    params = [(k, v) for k, v in plain if v != ""]
    params += [("order", "newest_first"), ("page", "1"), ("per_page", str(per_page)), ("currency", currency)]
    for name, ids in attributes.items():
        if ids:
            params.append((f"attribute_ids[{name}]", ",".join(ids)))
    return params


# --------------------------------------------------------------------------
# HTML fallback extraction
# --------------------------------------------------------------------------

def _product_to_api_shape(entry: dict) -> dict | None:
    """Converts one HTML ``{"id", "productItem": {...}}`` entry into the same
    snake_case shape the svc-catalogue API returns, so the parser has one format."""
    p = entry.get("productItem") if isinstance(entry.get("productItem"), dict) else entry
    if not isinstance(p, dict) or "id" not in p or "title" not in p:
        return None

    def money(m: object) -> dict | None:
        if not isinstance(m, dict):
            return None
        return {"amount": m.get("amount"), "currency_code": m.get("currencyCode") or m.get("currency_code")}

    box = p.get("itemBox") or p.get("item_box") or {}
    user = p.get("user") or {}
    return {
        "id": p["id"],
        "title": p.get("title"),
        "url": p.get("url"),
        "price": money(p.get("price")),
        "service_fee": money(p.get("serviceFee") or p.get("service_fee")),
        "total_item_price": money(p.get("totalItemPrice") or p.get("total_item_price")),
        "photos": [{"url": ph.get("url")} for ph in (p.get("photos") or []) if isinstance(ph, dict)],
        "photo": {"url": p.get("thumbnailUrl")} if p.get("thumbnailUrl") else None,
        "user": {"id": user.get("id"), "login": user.get("login")} if isinstance(user, dict) else {},
        "item_box": {
            "first_line": box.get("firstLine") or box.get("first_line"),
            "second_line": box.get("secondLine") or box.get("second_line"),
            "accessibility_label": box.get("accessibilityLabel") or box.get("accessibility_label"),
        } if isinstance(box, dict) else {},
        "favourite_count": p.get("favouriteCount"),
        "promoted": p.get("isPromoted"),
    }


def _items_from_text(text: str) -> list[dict]:
    """Finds the ``"items":{"items":[...]}`` array(s) of the catalog page.
    (Category trees also contain id/title/url objects - those must NOT be
    treated as listings, which is what the old generic scan got wrong.)"""
    decoder = json.JSONDecoder()
    found: dict[str, dict] = {}
    for match in _ITEMS_BLOCK_RE.finditer(text):
        try:
            array, _ = decoder.raw_decode(text, match.end() - 1)
        except ValueError:
            continue
        if not isinstance(array, list):
            continue
        for entry in array:
            if not isinstance(entry, dict):
                continue
            item = _product_to_api_shape(entry)
            if item and str(item.get("url") or "").find("/items/") != -1:
                found.setdefault(str(item["id"]), item)
    return list(found.values())


def extract_items_from_html(html: str) -> tuple[list[dict], int]:
    """Returns (items, next_f_chunk_count)."""
    legacy = _LEGACY_STORE_RE.search(html)
    if legacy:
        try:
            store = json.loads(legacy.group(1))
            items = list(store.get("items", {}).get("byId", {}).values())
            if items:
                return items, 0
        except ValueError:
            pass

    chunks = next_push_chunks(html)
    if chunks:
        items = _items_from_text("".join(chunks))
        if items:
            return items, len(chunks)
    return _items_from_text(html), len(chunks)


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------

class IdClock:
    """Schätzt aus der Artikel-Nummer, wie alt ein Artikel ist (Nummern steigen mit der Zeit).
    Merkt sich alle 20 s (Zeit, höchste Nummer) der letzten 2 h; Rate = Zuwachs je Minute im Fenster."""

    SAMPLE_EVERY = 20.0
    KEEP_SECONDS = 2 * 3600
    MIN_SPAN = 8 * 60          # erst ab 8 min Messung trauen
    FALLBACK_RATE = 20_000.0   # Nummern/min, wenn noch nicht gemessen (hoch = nachsichtig)
    MIN_RATE = 1_500.0

    def __init__(self) -> None:
        self.samples: "deque[tuple[float, int]]" = deque()
        self.max_id = 0

    def note(self, max_id: int, now: float | None = None) -> None:
        now = time.time() if now is None else now
        if max_id <= self.max_id:
            return
        self.max_id = max_id
        if not self.samples or now - self.samples[-1][0] >= self.SAMPLE_EVERY:
            self.samples.append((now, max_id))
        else:
            self.samples[-1] = (self.samples[-1][0], max_id)
        while self.samples and now - self.samples[0][0] > self.KEEP_SECONDS:
            self.samples.popleft()

    def seed(self, points: list[tuple[float, int]]) -> None:
        """Nach dem Start aus der DB (first_seen_at, Nummer) - damit die Uhr sofort stimmt."""
        best = 0
        for ts, item_id in sorted(points):
            if item_id > best:
                best = item_id
                if not self.samples or ts - self.samples[-1][0] >= self.SAMPLE_EVERY:
                    self.samples.append((ts, item_id))
        self.max_id = max(self.max_id, best)
        while self.samples and time.time() - self.samples[0][0] > self.KEEP_SECONDS:
            self.samples.popleft()

    def rate(self) -> float | None:
        """Nummern pro Minute (über die letzte Stunde, sonst alles Gemessene)."""
        if len(self.samples) < 2:
            return None
        t_last, id_last = self.samples[-1]
        first = self.samples[0]
        for point in self.samples:
            if t_last - point[0] <= 3600:
                first = point
                break
        span = t_last - first[0]
        if span < self.MIN_SPAN:
            return None
        return max(self.MIN_RATE, (id_last - first[1]) / span * 60)

    def age_minutes(self, item_id: int) -> float | None:
        if not self.max_id:
            return None
        gap = self.max_id - int(item_id)
        if gap <= 0:
            return 0.0
        return gap / (self.rate() or self.FALLBACK_RATE)


class VintedClient:
    """Wraps a shared `aiohttp.ClientSession` (anonymous - no account)."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session
        self._bootstrapped_domains: dict[str, float] = {}  # domain -> monotonic bootstrap time
        self.last_source: str = ""  # "api" | "html" - shown by debug_fetch
        self.gate = DetailGate()  # Ampel für Artikel-/Verkäuferseiten (scraper/detail_gate.py)
        self._item_cache: "OrderedDict[str, tuple[float, dict]]" = OrderedDict()
        self._item_inflight: dict[str, asyncio.Future] = {}
        self.max_item_id: int = 0  # newest Vinted item id seen in any search
        self.id_clock = IdClock()  # Alter aus der Artikel-Nummer schätzen (veraltete Artikel erkennen)
        self.stale_max_minutes = STALE_MAX_MINUTES  # Einstellung stale_max_minutes (Poller lädt sie)
        self.fresh = FreshRotation()  # Frische Suche: wechselnde, gleichwertige Schreibweise (scraper/fresh_search.py)

    def _observe_ids(self, items: list[dict]) -> None:
        for item in items:
            try:
                self.max_item_id = max(self.max_item_id, int(item.get("id") or 0))
            except (TypeError, ValueError):
                continue
        self.id_clock.note(self.max_item_id)

    def item_age_minutes(self, item_id: str | int) -> float | None:
        """Geschätztes Alter (min) aus der Artikel-Nummer; None = unbekannt."""
        try:
            return self.id_clock.age_minutes(int(item_id))
        except (TypeError, ValueError):
            return None

    def is_fresh(self, item_id: str | int) -> bool:
        """False für alte Artikel, die nur neu aussehen (hochgeschoben/reaktiviert/Preis geändert).
        Grenze: geschätztes Alter > stale_max_minutes (Standard 30 min, Nummern-Uhr)."""
        age = self.item_age_minutes(item_id)
        if age is None:
            return True
        return age <= self.stale_max_minutes

    def is_within_days(self, item_id: str | int, days: float) -> bool:
        """Grob: Artikel höchstens ``days`` Tage alt (Vinted vergibt ~14,3 Mio. Nummern/Tag, gemessen 24.11.)."""
        try:
            return not self.max_item_id or int(item_id) >= self.max_item_id - days * IDS_PER_DAY
        except (TypeError, ValueError):
            return False

    def is_recent(self, item_id: str | int) -> bool:
        """Grobe Grenze (~6-10 h) für Marktdaten - dort zählen auch etwas ältere Inserate."""
        try:
            return not self.max_item_id or int(item_id) >= self.max_item_id - STALE_ID_GAP
        except (TypeError, ValueError):
            return True

    def _timeout(self) -> aiohttp.ClientTimeout:
        return aiohttp.ClientTimeout(total=get_settings().http_timeout_seconds)

    def _anon_id(self, domain: str) -> str:
        # filter_cookies picks the cookie the browser would actually send
        # (avoids grabbing a stale duplicate with another domain attribute).
        morsel = self._session.cookie_jar.filter_cookies(f"https://www.{domain}/").get("anon_id")
        return morsel.value if morsel else ""

    def reset_session(self, domain: str) -> None:
        """Throws away all cookies of ``domain`` so the next request starts a
        brand-new anonymous session."""
        try:
            self._session.cookie_jar.clear_domain(domain)
        except Exception:  # very old aiohttp
            self._session.cookie_jar.clear()
        self._bootstrapped_domains.pop(domain, None)

    async def _ensure_cookies(self, domain: str, *, force: bool = False) -> None:
        started = self._bootstrapped_domains.get(domain)
        expired = started is not None and time.monotonic() - started > SESSION_MAX_AGE_SECONDS
        if started is not None and not force and not expired:
            return
        if force or expired:
            logger.info("Baue anonyme Vinted-Sitzung für %s neu auf", domain)
            self.reset_session(domain)
        async with self._session.get(f"https://www.{domain}/", headers=HTML_HEADERS, timeout=self._timeout()) as resp:
            if resp.status >= 400:
                logger.warning("Cookie bootstrap for %s returned HTTP %s", domain, resp.status)
            await resp.read()
        self._bootstrapped_domains[domain] = time.monotonic()

    async def search(
        self,
        *,
        country: str,
        search_text: str,
        price_from: float | None,
        price_to: float | None,
        order: str = "newest_first",
        page: int = 1,
        per_page: int = 48,
        source_url: str = "",
        locale_country: str | None = None,
        fresh_key: object | None = None,
    ) -> list[dict]:
        """locale_country: andere Vinted-Sprache für diese Abfrage (scraper/locale_fan.py).
        fresh_key: z. B. die Filter-ID -> Frische Suche (scraper/fresh_search.py): jede Abfrage mit einer
        anderen, gleichwertigen Schreibweise, damit Vinted kein bis zu 2 min altes Ergebnis liefert.
        Returns raw item dicts (svc-catalogue shape). Server-side filtering:
        everything from a pasted link, otherwise search text + price. Brand/
        size/etc. typed into the dashboard are matched client-side."""
        if source_url:
            from filters.vinted_url import normalize_vinted_url

            try:  # repairs links stored before the duplicate fix (pasted twice etc.)
                source_url = normalize_vinted_url(source_url)
            except ValueError:
                pass
            parts = urlsplit(source_url)
            host = (parts.hostname or "").lower()
            domain = host[4:] if host.startswith("www.") else host
            plain, attributes = catalog_params_from_url(source_url)
        else:
            domain = resolve_domain(country)
            plain = [("search_text", search_text)]
            if price_from is not None:
                plain.append(("price_from", str(price_from)))
            if price_to is not None:
                plain.append(("price_to", str(price_to)))
            attributes = {}

        params = build_api_params(
            plain=plain, attributes=attributes, currency=resolve_currency(country), per_page=per_page,
        )
        enforce_min = None
        if fresh_key is not None:
            # Gedreht wird je SUCHANFRAGE (nicht je Filter): zwei Filter mit gleichem Link teilen sich bei Vinted
            # denselben Speicherplatz und dürfen nicht dieselbe Schreibweise kurz nacheinander benutzen.
            rotation_key = (domain, locale_country or country, tuple(sorted(params)))
            params, enforce_min = apply_variant(params, self.fresh.pick(rotation_key))
        await self._ensure_cookies(domain)

        try:
            items = await self._search_api(domain=domain, country=country, params=params,
                                           locale_country=locale_country)
            items = drop_below(items, enforce_min)
            self.last_source = "api"
            self._observe_ids(items)
            return items
        except VintedBlockedError:
            raise
        except Exception as exc:
            if locale_country:  # fremde Sprache ist nur ein Zusatz - kein HTML-Ausweichweg
                raise
            logger.info("svc-catalogue failed for %s (%s: %s) - trying HTML page", domain, type(exc).__name__, exc)

        self.last_source = "html"
        items = await self._search_html(domain=domain, source_url=source_url, plain=plain, country=country)
        if not items:
            # Both routes empty -> session is most likely stale; start fresh next poll.
            self.reset_session(domain)
        self._observe_ids(items)
        return items

    async def _search_api(self, *, domain: str, country: str, params: list[tuple[str, str]],
                          locale_country: str | None = None) -> list[dict]:
        url = f"https://api.{domain}/svc-catalogue/items"
        locale = resolve_locale(locale_country or country)
        for attempt in (1, 2):
            headers = {
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",   # so gemessen - nur Locale wechselt
                "Locale": locale,
                "X-Anon-Id": self._anon_id(domain),
                "Origin": f"https://www.{domain}",
                "Referer": f"https://www.{domain}/",
            }
            async with self._session.get(url, params=params, headers=headers, timeout=self._timeout()) as resp:
                if resp.status == 401 and attempt == 1:
                    # anonymous session expired -> fetch fresh cookies once
                    await self._ensure_cookies(domain, force=True)
                    continue
                if resp.status in (403, 429):
                    raise VintedBlockedError(
                        f"Vinted antwortet mit HTTP {resp.status} für {domain} (Bot-Schutz). Poll-Intervall erhöhen."
                    )
                resp.raise_for_status()
                payload = _json_loads(await resp.read())
            items = payload.get("items")
            if not isinstance(items, list):
                raise ValueError("Antwort enthält keine 'items'-Liste")
            base = f"https://www.{domain}"
            for item in items:
                u = item.get("url")
                if isinstance(u, str) and u.startswith("/"):
                    item["url"] = base + u
            return items
        raise RuntimeError("svc-catalogue: 401 auch nach neuem Cookie")

    async def _search_html(self, *, domain: str, source_url: str, plain: list[tuple[str, str]], country: str) -> list[dict]:
        if source_url:
            parts = urlsplit(source_url)
            path = parts.path or "/catalog"
            params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in _HTML_DROP_KEYS]
        else:
            path = "/catalog"
            params = list(plain)
        params += [("order", "newest_first"), ("page", "1")]
        if not any(k == "currency" for k, _ in params):
            params.append(("currency", resolve_currency(country)))

        async with self._session.get(
            f"https://www.{domain}{path}", params=params, headers=HTML_HEADERS, timeout=self._timeout()
        ) as resp:
            if resp.status in (403, 429):
                raise VintedBlockedError(
                    f"Vinted antwortet mit HTTP {resp.status} für {domain} (Bot-Schutz). Poll-Intervall erhöhen."
                )
            resp.raise_for_status()
            html = await resp.text()

        items, chunks = await asyncio.to_thread(extract_items_from_html, html)
        base = f"https://www.{domain}"
        for item in items:
            u = item.get("url")
            if isinstance(u, str) and u.startswith("/"):
                item["url"] = base + u
        if not items:
            logger.warning(
                "Keine Inserate auf %s erkannt (HTML %d Bytes, %d next_f-Chunks). "
                "Diagnose: docker compose exec backend python -m scraper.debug_fetch",
                domain, len(html), chunks,
            )
        return items

    async def _enter(self, priority: str = HIT, wait_pause: float = 0.0) -> None:
        try:
            await self.gate.enter(priority, wait_pause=wait_pause)
        except GateClosed as exc:
            raise VintedBlockedError(str(exc)) from None

    def _pause_details(self, what: str = "") -> None:
        self.gate.blocked(what)

    def details_pause_left(self) -> float:
        return self.gate.pause_left()

    async def item_details(self, url: str, *, priority: str = HIT, wait_pause: float = 0.0) -> dict:
        """Description, upload age and seller rating from the item page.
        23.11.: 10 min gemerkt + gleichzeitige Abrufe desselben Artikels (Poller, Radar, 🔎) nur einmal."""
        key = url.split("?", 1)[0]
        hit = self._item_cache.get(key)
        if hit and time.monotonic() - hit[0] < ITEM_CACHE_SECONDS:
            return dict(hit[1])
        running = self._item_inflight.get(key)
        if running is not None:
            return dict(await asyncio.shield(running))
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._item_inflight[key] = fut
        try:
            await self._enter(priority, wait_pause)
            try:
                details = await fetch_item_details(self._session, url)
            except VintedBlockedError as exc:
                self._pause_details(f"Artikelseite: {exc}")
                raise
            self.gate.ok()
            self._item_cache[key] = (time.monotonic(), details)
            while len(self._item_cache) > 3000:
                self._item_cache.popitem(last=False)
            fut.set_result(details)
            return dict(details)
        except BaseException as exc:
            if not fut.done():
                fut.set_exception(exc if isinstance(exc, Exception) else VintedBlockedError("abgebrochen"))
                fut.exception()  # als „abgeholt“ markieren (keine Warnung, wenn niemand wartet)
            raise
        finally:
            self._item_inflight.pop(key, None)

    async def item_status(self, item_id: str, domain: str = DEFAULT_DOMAIN, *, priority: str = BACKGROUND,
                          wait_pause: float = 0.0) -> dict:
        """{"status": active|reserved|sold|deleted, "favourites": int|None,
        "price": float|None} - read from the item page (sold items stay
        online with is_closed=true, deleted ones answer 404).
        Immer frisch (kein Zwischenspeicher) - Knopf 🔄 Verfügbarkeit prüfen nutzt priority="user"."""
        await self._enter(priority, wait_pause)
        async with self._session.get(
            f"https://www.{domain}/items/{item_id}", headers=HTML_HEADERS,
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            if resp.status in (403, 429):
                self._pause_details(f"Artikelseite HTTP {resp.status}")
                raise VintedBlockedError(f"Artikelseite: HTTP {resp.status}")
            if resp.status in (404, 410):
                self.gate.ok()
                return {"status": "deleted", "favourites": None, "price": None, "seller_reviews": None}
            resp.raise_for_status()
            html = await resp.text()
        self.gate.ok()
        return await asyncio.to_thread(extract_item_status, html)

    async def seller_details(self, seller_id: str, domain: str = DEFAULT_DOMAIN, *, priority: str = HIT,
                             wait_pause: float = 0.0) -> dict:
        """Seller country/avatar/rating. Cached for a day per seller."""
        cache = self.__dict__.setdefault("_seller_cache", {})
        hit = cache.get(seller_id)
        if hit and time.monotonic() - hit[0] < 86400:
            return hit[1]
        await self._enter(priority, wait_pause)
        details = None
        try:  # 23.11.: JSON /api/v2/users/<id> = 4 KB in ~130 ms statt Profilseite 1,4 MB in ~350 ms (+ Auswerten)
            details = await self._seller_details_api(seller_id, domain)
        except VintedBlockedError:
            raise
        except Exception as exc:  # noqa: BLE001 - Ausweichweg Profilseite
            logger.debug("users-API für Verkäufer %s: %s - Profilseite", seller_id, exc)
        if not details:
            async with self._session.get(
                f"https://www.{domain}/member/{seller_id}", headers=HTML_HEADERS,
                timeout=aiohttp.ClientTimeout(total=8),
            ) as resp:
                if resp.status in (403, 429):
                    self._pause_details(f"Profilseite HTTP {resp.status}")
                    raise VintedBlockedError(f"Profilseite: HTTP {resp.status}")
                resp.raise_for_status()
                html = await resp.text()
            details = await asyncio.to_thread(extract_seller_details, html, seller_id)
        self.gate.ok()
        if len(cache) > 5000:
            cache.clear()
        cache[seller_id] = (time.monotonic(), details)
        return details

    async def _seller_details_api(self, seller_id: str, domain: str) -> dict:
        """Land/Bewertung/Avatar über die kleine JSON-Antwort (gleiche Felder wie auf der Profilseite)."""
        await self._ensure_cookies(domain)
        for attempt in (1, 2):
            headers = {
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
                "X-Anon-Id": self._anon_id(domain),
                "Referer": f"https://www.{domain}/member/{seller_id}",
            }
            async with self._session.get(f"https://www.{domain}/api/v2/users/{seller_id}", headers=headers,
                                         timeout=aiohttp.ClientTimeout(total=5)) as resp:
                if resp.status == 401 and attempt == 1:
                    await self._ensure_cookies(domain, force=True)
                    continue
                if resp.status in (403, 429):
                    self._pause_details(f"Verkäufer-Daten HTTP {resp.status}")
                    raise VintedBlockedError(f"Verkäufer-Daten: HTTP {resp.status}")
                if resp.status != 200:
                    return {}
                payload = _json_loads(await resp.read())
            user = payload.get("user") if isinstance(payload, dict) else None
            return seller_details_from_user(user) if isinstance(user, dict) else {}
        return {}

    async def _seller_profile_api(self, seller_id: str, domain: str, wardrobe: int = 20) -> dict:
        await self._ensure_cookies(domain)
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
            "X-Anon-Id": self._anon_id(domain),
            "Referer": f"https://www.{domain}/member/{seller_id}",
        }
        async with self._session.get(f"https://www.{domain}/api/v2/users/{seller_id}", headers=headers,
                                     timeout=aiohttp.ClientTimeout(total=8)) as resp:
            if resp.status in (403, 429):
                self._pause_details(f"Verkäufer-Daten HTTP {resp.status}")
                raise VintedBlockedError(f"Verkäufer-Daten: HTTP {resp.status}")
            if resp.status != 200:
                return {}
            payload = _json_loads(await resp.read())
        user = payload.get("user") if isinstance(payload, dict) else None
        if not isinstance(user, dict) or "given_item_count" not in user:
            return {}
        out = profile_from_user(user)
        items = await self.seller_wardrobe(seller_id, domain, per_page=max(1, min(96, wardrobe)))
        out["items"] = [wardrobe_item_summary(it) for it in items if isinstance(it, dict) and it.get("id") is not None]
        return out

    async def seller_wardrobe(self, seller_id: str, domain: str = DEFAULT_DOMAIN, per_page: int = 10) -> list[dict]:
        """Neueste Artikel eines Verkäufers (Kleiderschrank, kleine JSON-Antwort ~5 KB).
        Dort steht ein neuer Artikel SOFORT - Vinteds Suche zeigt ihn erst bis zu ~2 min
        später (gemessen 21.11.2026). Grundlage des Verkäufer-Radars (scraper/seller_radar.py)."""
        await self._ensure_cookies(domain)
        url = f"https://www.{domain}/api/v2/wardrobe/{seller_id}/items"
        params = [("page", "1"), ("per_page", str(per_page)), ("order", "newest_first")]
        for attempt in (1, 2):
            headers = {
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
                "X-Anon-Id": self._anon_id(domain),
                "Referer": f"https://www.{domain}/member/{seller_id}",
            }
            async with self._session.get(url, params=params, headers=headers,
                                         timeout=aiohttp.ClientTimeout(total=8)) as resp:
                if resp.status == 401 and attempt == 1:
                    await self._ensure_cookies(domain, force=True)
                    continue
                if resp.status in (403, 429):
                    raise VintedBlockedError(f"Kleiderschrank: HTTP {resp.status}")
                if resp.status in (404, 410):
                    return []
                resp.raise_for_status()
                payload = _json_loads(await resp.read())
            items = payload.get("items") if isinstance(payload, dict) else None
            if not isinstance(items, list):
                return []
            base = f"https://www.{domain}"
            for item in items:
                u = item.get("url")
                if isinstance(u, str) and u.startswith("/"):
                    item["url"] = base + u
            return items
        return []

    async def seller_profile(self, seller_id: str, domain: str = DEFAULT_DOMAIN, *, priority: str = BACKGROUND,
                             wardrobe: int = 20) -> dict:
        """Counters + 20 newest wardrobe items of a seller (not cached). See extract_seller_profile.
        23.11.: zuerst über die JSON-Adressen users + wardrobe (~8 KB statt 1,4 MB Profilseite -> weniger
        Vinted-Drosselung der Detailseiten, weniger Rechenzeit); Profilseite nur als Ausweichweg."""
        await self._enter(priority)
        try:
            profile = await self._seller_profile_api(seller_id, domain, wardrobe)
            if profile:
                return profile
        except VintedBlockedError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("Profil-API für %s: %s - Profilseite", seller_id, exc)
        async with self._session.get(
            f"https://www.{domain}/member/{seller_id}", headers=HTML_HEADERS,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status in (403, 429):
                self._pause_details(f"Profilseite HTTP {resp.status}")
                raise VintedBlockedError(f"Profilseite: HTTP {resp.status}")
            if resp.status in (404, 410):
                return {"deleted": True}
            resp.raise_for_status()
            html = await resp.text()
        return await asyncio.to_thread(extract_seller_profile, html, seller_id)

    async def close(self) -> None:
        self._bootstrapped_domains.clear()


# --------------------------------------------------------------------------
# Item detail page (description, upload age, seller rating)
# --------------------------------------------------------------------------

_AGE_UNITS = (
    # (prefixes, seconds) - German, English, French, Italian, Spanish, Dutch, Polish
    (("sek", "sec", "s.", "seg", "sek."), 1),
    (("min",), 60),
    (("std", "stun", "h", "hour", "heure", "ora", "hora", "uur", "godz"), 3600),
    (("tag", "day", "jour", "giorn", "día", "dia", "dag", "dzie", "dni"), 86400),
    (("woche", "week", "semaine", "settiman", "semana", "tydz", "tyg"), 7 * 86400),
    (("monat", "month", "mois", "mes", "maand", "mies"), 30 * 86400),
    (("jahr", "year", "an", "ann", "año", "jaar", "rok", "lat"), 365 * 86400),
)
_JUST_NOW = ("gerade", "wenigen sek", "few sec", "quelques sec", "pochi sec", "unos seg", "just now", "à l'instant", "a l'instant", "adesso", "ahora", "zojuist", "przed chwil")


def parse_upload_age_seconds(text: str) -> float | None:
    """'4 Min.' -> 240, 'vor 2 Stunden' -> 7200, 'Gerade eben' -> 0."""
    t = (text or "").strip().lower()
    if not t:
        return None
    if any(j in t for j in _JUST_NOW):
        return 0.0
    m = re.search(r"(\d+)\s*([^\d\s]+)", t)
    if not m:
        return None
    number, unit = int(m.group(1)), m.group(2)
    for prefixes, seconds in _AGE_UNITS:
        if any(unit.startswith(p) for p in prefixes):
            return float(number * seconds)
    return None


def extract_item_details(html: str) -> dict:
    """Reads the server-rendered "plugins" of an /items/<id> page."""
    chunks = next_push_chunks(html)
    text = "".join(chunks) or html
    details: dict = {}
    idx = text.find('"plugins":[')
    if idx != -1:
        try:
            plugins, _ = json.JSONDecoder().raw_decode(text, idx + len('"plugins":'))
        except ValueError:
            plugins = []
        for plugin in plugins if isinstance(plugins, list) else []:
            if not isinstance(plugin, dict):
                continue
            name, data = plugin.get("name"), plugin.get("data") or {}
            photos = data.get("photos") if isinstance(data, dict) else None
            if isinstance(photos, list) and "image_urls" not in details:
                urls = [p.get("url") for p in photos if isinstance(p, dict) and p.get("url")]
                if urls:
                    details["image_urls"] = urls
            if name == "description" and isinstance(data.get("description"), str):
                details["description"] = data["description"]
            elif name == "attributes":
                for attr in data.get("attributes") or []:
                    if attr.get("code") == "upload_date":
                        details["upload_age_text"] = (attr.get("data") or {}).get("value")
                    elif attr.get("code") == "color":
                        details["color"] = (attr.get("data") or {}).get("value")
            elif name in ("buy", "ask_seller") and data.get("seller_id") and "seller_id" not in details:
                details["seller_id"] = str(data["seller_id"])
            elif name == "user_info_header":
                rep = data.get("feedback_reputation")
                if isinstance(rep, (int, float)):
                    details["seller_rating"] = round(float(rep) * 5, 1)  # 0..1 -> stars
                if isinstance(data.get("feedback_count"), int):
                    details["seller_reviews_count"] = data["feedback_count"]
                if data.get("name"):
                    details["seller_login"] = data["name"]
    if "description" not in details:
        m = re.search(r'"@type":"Product".{0,400}?"description":"((?:[^"\\]|\\.)*)"', text)
        if m:
            try:
                details["description"] = json.loads(f'"{m.group(1)}"')
            except ValueError:
                pass
    if details.get("upload_age_text"):
        details["upload_age_seconds"] = parse_upload_age_seconds(details["upload_age_text"])
    details.update(_catalog_and_brand(text))
    return details


_CATALOG_URL_RE = re.compile(r"/catalog/(\d+)")
_BRAND_ID_RE = re.compile(r'"brand_id":"?(\d+)')
_CATALOG_ID_RE = re.compile(r'"catalog_id":"?(\d+)')


def _catalog_and_brand(text: str) -> dict:
    """Kategorie-Pfad (alle Ebenen, z. B. Herren > Kleidung > Polohemden) und Marken-Nummer
    aus dem "breadcrumbs"-Block der Artikelseite. Damit prüft der Verkäufer-Radar
    ``catalog[]=``/``brand_ids[]=`` eines Filter-Links genau so wie Vinteds Suche."""
    idx = text.find('"breadcrumbs":[')
    if idx == -1:
        return {}
    out: dict = {}
    try:
        crumbs, _ = _JSON_DECODER.raw_decode(text, idx + len('"breadcrumbs":'))
    except ValueError:
        crumbs = []
    ids: list[str] = []
    titles: list[str] = []
    for crumb in crumbs if isinstance(crumbs, list) else []:
        if not isinstance(crumb, dict):
            continue
        m = _CATALOG_URL_RE.search(str(crumb.get("url") or ""))
        if m and m.group(1) not in ids:
            ids.append(m.group(1))
        if crumb.get("title"):
            titles.append(str(crumb["title"]))
    window = text[max(0, idx - 300): idx + 4000]
    m = _CATALOG_ID_RE.search(window)
    if m and m.group(1) not in ids:
        ids.append(m.group(1))
    m = _BRAND_ID_RE.search(window)
    if m:
        out["brand_id"] = m.group(1)
    if ids:
        out["catalog_ids"] = ids
    if titles:
        out["catalog_titles"] = titles
    return out


async def fetch_item_details(session: aiohttp.ClientSession, url: str, *, timeout: float = 8.0) -> dict:
    async with session.get(url, headers=HTML_HEADERS, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
        if resp.status in (403, 429):
            raise VintedBlockedError(f"Artikelseite: HTTP {resp.status}")
        resp.raise_for_status()
        html = await resp.text()
    # 1-2 MB HTML auswerten dauert ~0,2 s - im Nebenfaden, sonst steht so lange alles (auch Discord)
    return await asyncio.to_thread(extract_item_details, html)


def extract_item_status(html: str) -> dict:
    chunks = next_push_chunks(html)
    text = "".join(chunks) or html

    def flag(name: str) -> bool | None:
        m = re.search(r'"%s"\s*:\s*(true|false)' % name, text)
        return None if m is None else m.group(1) == "true"

    fav = re.search(r'"favourite_count"\s*:\s*(\d+)', text)
    price = re.search(r'"price"\s*:\s*\{\s*"amount"\s*:\s*"([\d.]+)"', text)
    # seller's review count (plugin "user_info_header") - tells resellers apart, free with the status check
    reviews = re.search(r'"feedback_count"\s*:\s*(\d+)', text)
    if flag("is_hidden"):
        status = "deleted"
    elif flag("is_closed"):
        status = "sold"
    elif flag("is_reserved"):
        status = "reserved"
    elif flag("is_closed") is None and flag("can_buy") is None:
        status = "unknown"
    else:
        status = "active"
    return {
        "status": status,
        "favourites": int(fav.group(1)) if fav else None,
        "price": float(price.group(1)) if price else None,
        "seller_reviews": int(reviews.group(1)) if reviews else None,
    }


def seller_details_from_user(user: dict) -> dict:
    if "login" not in user:
        return {}
    rep = user.get("feedback_reputation")
    photo = user.get("photo") if isinstance(user.get("photo"), dict) else {}
    return {
        "seller_login": user.get("login"),
        "seller_country": (user.get("country_iso_code") or user.get("country_code") or None),
        "seller_photo_url": photo.get("url"),
        "seller_rating": round(float(rep) * 5, 1) if isinstance(rep, (int, float)) else None,
        "seller_reviews_count": user.get("feedback_count") if isinstance(user.get("feedback_count"), int) else None,
    }


def extract_seller_details(html: str, seller_id: str | int) -> dict:
    """Country, avatar, rating of a seller from the /member/<id> page."""
    chunks = next_push_chunks(html)
    text = "".join(chunks) or html
    decoder = json.JSONDecoder()
    for m in re.finditer(r'\{\s*"id"\s*:\s*"?%s"?\s*,' % re.escape(str(seller_id)), text):
        try:
            user, _ = decoder.raw_decode(text, m.start())
        except ValueError:
            continue
        if not isinstance(user, dict) or "login" not in user:
            continue
        return seller_details_from_user(user)
    return {}


def profile_from_user(user: dict) -> dict:
    def num(key: str) -> int | None:
        v = user.get(key)
        return v if isinstance(v, int) else None

    return {
        "login": user.get("login") or "",
        "country": (user.get("country_iso_code") or user.get("country_code") or "").upper(),
        "business": bool(user.get("business")),
        "reviews": num("feedback_count"),
        "active_items": num("item_count"),
        "sold_total": num("given_item_count"),
        "bought_total": num("taken_item_count"),
        "followers": num("followers_count"),
        "on_holiday": bool(user.get("is_on_holiday")),
        "about": str(user.get("about") or "")[:800],
    }


def wardrobe_item_summary(it: dict) -> dict:
    box = it.get("item_box") or {}
    second = str(box.get("second_line") or "")
    price = it.get("price") or {}
    try:
        amount = float(price.get("amount")) if isinstance(price, dict) else float(price)
    except (TypeError, ValueError):
        amount = None
    return {
        "id": str(it["id"]),
        "title": it.get("title") or "",
        "url": it.get("url") or "",
        "brand": (it.get("brand") if isinstance(it.get("brand"), str) else "")
                 or brand_from_box(box, it.get("title") or "") or "",
        "size": second.split("·")[0].strip() if "·" in second else "",
        "condition": it.get("status") or (second.split("·")[-1].strip() if second else ""),
        "price": amount,
        "favourites": it.get("favourite_count"),
        "sold": bool(it.get("is_closed")),
        "reserved": bool(it.get("is_reserved")),
    }


def extract_seller_profile(html: str, seller_id: str | int) -> dict:
    """Public shop numbers of a seller plus the 20 newest wardrobe items.

    Only what the market analysis needs is kept (no e-mail/real name/etc.):
    login, country, business, reviews, active/sold/bought item counts,
    followers and per item: id, title, brand, condition, price, sold/reserved.
    """
    chunks = next_push_chunks(html)
    text = "".join(chunks) or html
    decoder = json.JSONDecoder()
    out: dict = {}
    for m in re.finditer(r'\{\s*"id"\s*:\s*"?%s"?\s*,' % re.escape(str(seller_id)), text):
        try:
            user, _ = decoder.raw_decode(text, m.start())
        except ValueError:
            continue
        if not isinstance(user, dict) or "given_item_count" not in user:
            continue

        def num(key: str) -> int | None:
            v = user.get(key)
            return v if isinstance(v, int) else None

        out = {
            "login": user.get("login") or "",
            "country": (user.get("country_iso_code") or user.get("country_code") or "").upper(),
            "business": bool(user.get("business")),
            "reviews": num("feedback_count"),
            "active_items": num("item_count"),
            "sold_total": num("given_item_count"),
            "bought_total": num("taken_item_count"),
            "followers": num("followers_count"),
            "on_holiday": bool(user.get("is_on_holiday")),
            # "Über mich" text - resellers write "vintage shop", "daily shipping", "bundle discount", insta ...
            "about": str(user.get("about") or "")[:800],
        }
        break
    items: list[dict] = []
    idx = text.find('"items":[{')
    if idx != -1:
        try:
            raw, _ = decoder.raw_decode(text, idx + len('"items":'))
        except ValueError:
            raw = []
        for it in raw if isinstance(raw, list) else []:
            if not isinstance(it, dict) or it.get("id") is None:
                continue
            box = it.get("itemBox") or it.get("item_box") or {}
            second = str(box.get("secondLine") or box.get("second_line") or "")
            price = it.get("price") or {}
            try:
                amount = float(price.get("amount")) if isinstance(price, dict) else float(price)
            except (TypeError, ValueError):
                amount = None
            items.append({
                "id": str(it["id"]),
                "title": it.get("title") or "",
                "url": it.get("url") or "",
                "brand": box.get("firstLine") or box.get("first_line") or "",
                "size": second.split("·")[0].strip() if "·" in second else "",
                "condition": second.split("·")[-1].strip() if second else "",
                "price": amount,
                "favourites": it.get("favouriteCount", it.get("favourite_count")),
                "sold": bool(it.get("isClosed", it.get("is_closed"))),
                "reserved": bool(it.get("isReserved", it.get("is_reserved"))),
            })
    out["items"] = items
    return out
