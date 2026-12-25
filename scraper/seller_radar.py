"""
Verkäufer-Radar: fängt neue Artikel ab, BEVOR Vinteds Suche sie zeigt.

Gemessen 21.11.2026: Vinteds Suche (svc-catalogue und auch die Webseite) schaltet neue
Artikel nur alle ~120 s frei. Im Kleiderschrank des Verkäufers
(``/api/v2/wardrobe/<id>/items``) steht ein neuer Artikel dagegen SOFORT
(Wettlauf: Kleiderschrank 0 s, Suche 122 s später).

Idee: Wer gerade etwas hochlädt, das zu einem Filter passt, lädt oft gleich noch mehr hoch
(Kleiderschrank ausmisten, Händler stellt Ware ein). Diese Verkäufer schauen wir direkt im
Kleiderschrank an:

- "frisch": Verkäufer eines NEUEN Artikels in einer Filter-Suche -> 20 min lang, alle ~15 s
- "Stamm":  Verkäufer mit >= 2 gemeldeten Treffern im selben Filter (30 Tage) -> alle ~90 s

Fester Takt: höchstens EIN Kleiderschrank-Abruf je ``RADAR_STEP_SECONDS`` (Antwort ~5 KB).
Neue Artikel werden gegen den Filter-Link geprüft wie bei Vinted: Preis, Größe (gelernt aus
den eigenen Suchergebnissen des Filters), Marke + Kategorie (Artikelseite: brand_id und
Kategorie-Pfad), Suchwörter (Titel, Marke, Beschreibung, Kategorie-Namen). Was der Radar nicht
sicher prüfen kann (z. B. Zustand/Farbe im Link), überlässt er der normalen Suche.
Doppelte Meldungen gibt es nicht: die normale Suche findet den Artikel später als "gemeldet" vor.

Kein Umgehen des Bot-Schutzes, keine Proxys: dieselbe Verbindung wie die Suche, nur eine
zusätzliche, gedrosselte Abfrage. Bei 403/429 pausiert nur der Radar (1 min, verdoppelt bis
30 min) - die Suche hat Vorrang. Aus: Einstellung ``seller_radar_enabled`` = "0".
"""

from __future__ import annotations

import asyncio
import logging
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import aiohttp
from sqlalchemy import func, select

from database.models import Listing, Notification, SearchFilter
from database.session import session_scope
from filters.schemas import ParsedListing
from scraper.parser import parse_item
from scraper.vinted_client import VintedBlockedError, catalog_params_from_url, resolve_domain

logger = logging.getLogger("scraper.seller_radar")

RADAR_STEP_SECONDS = 8.0          # 18.12.: 1,5 -> 8 s (IP-Sperre, Hintergrund darf langsam sein)
MIN_STEP_SECONDS = 1.0
FRESH_WATCH_SECONDS = 20 * 60
FRESH_RECHECK_SECONDS = 60.0       # 18.12.: 15 -> 60 s
REGULAR_RECHECK_SECONDS = 300.0    # 18.12.: 90 -> 300 s
REGULAR_REFRESH_SECONDS = 30 * 60
REGULAR_MIN_HITS = 2
MAX_WATCHED = 60
MAX_REGULARS = 30
PAUSE_START_SECONDS = 60.0
PAUSE_MAX_SECONDS = 30 * 60.0
RULES_CACHE_SECONDS = 30.0
SEEN_PER_FILTER = 3000

# Was der Radar aus einem Filter-Link selbst prüfen kann. Alles andere -> nur normale Suche.
SUPPORTED_ATTRIBUTES = {"catalog", "brand", "size"}
SUPPORTED_PLAIN = {"search_text", "price_from", "price_to", "referrer"}

_DOMAIN_COUNTRY = {"vinted.de": "de", "vinted.at": "at", "vinted.fr": "fr", "vinted.it": "it",
                   "vinted.es": "es", "vinted.nl": "nl", "vinted.be": "be", "vinted.pl": "pl",
                   "vinted.co.uk": "uk", "vinted.cz": "cz", "vinted.lt": "lt", "vinted.lu": "lu",
                   "vinted.pt": "pt", "vinted.se": "se", "vinted.dk": "dk", "vinted.fi": "fi"}


def norm(text: str | None) -> str:
    """Kleinschreibung, ohne Akzente/Apostrophe, Satzzeichen -> Leerzeichen ("Levi's" -> "levis")."""
    text = unicodedata.normalize("NFKD", (text or "").replace("'", "").replace("’", "").replace("`", ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()
    return " ".join("".join(ch if ch.isalnum() else " " for ch in text).split())


def _float(value) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


@dataclass
class Rule:
    """Was ein Filter verlangt - in der Form, die der Radar selbst prüfen kann."""
    filter_id: int
    domain: str
    country: str
    words: list[str] = field(default_factory=list)
    price_from: float | None = None
    price_to: float | None = None
    catalogs: set[str] = field(default_factory=set)
    brands: set[str] = field(default_factory=set)
    sizes: bool = False  # Größen im Link -> nur Größen, die die Suche dieses Filters schon geliefert hat


def build_rule(search_filter, search_text: str = "") -> Rule | None:
    """None = diesen Filter kann der Radar nicht sicher prüfen (dann nur normale Suche)."""
    source_url = (search_filter.source_url or "").strip()
    if not source_url:
        return Rule(
            filter_id=search_filter.id, domain=resolve_domain(search_filter.country),
            country=search_filter.country, words=norm(search_text).split(),
            price_from=search_filter.price_min, price_to=search_filter.price_max,
        )
    try:
        from filters.vinted_url import normalize_vinted_url
        source_url = normalize_vinted_url(source_url)
    except ValueError:
        pass
    host = (urlsplit(source_url).hostname or "").lower()
    domain = host[4:] if host.startswith("www.") else host
    plain, attributes = catalog_params_from_url(source_url)
    if set(attributes) - SUPPORTED_ATTRIBUTES:
        return None
    values: dict[str, str] = {}
    for key, value in plain:
        if key not in SUPPORTED_PLAIN:
            return None
        values[key] = value
    price_from = _float(values.get("price_from"))
    price_to = _float(values.get("price_to"))
    if search_filter.price_min is not None:
        price_from = max(price_from or 0.0, float(search_filter.price_min))
    if search_filter.price_max is not None:
        price_to = min(price_to, float(search_filter.price_max)) if price_to is not None else float(search_filter.price_max)
    return Rule(
        filter_id=search_filter.id, domain=domain or resolve_domain(search_filter.country),
        country=_DOMAIN_COUNTRY.get(domain, search_filter.country), words=norm(values.get("search_text")).split(),
        price_from=price_from, price_to=price_to,
        catalogs=set(attributes.get("catalog", [])), brands=set(attributes.get("brand", [])),
        sizes=bool(attributes.get("size")),
    )


@dataclass
class _Watch:
    domain: str
    until: float | None          # None = Stamm-Verkäufer (bis zur nächsten Auffrischung)
    recheck: float
    next_due: float
    baseline: set[str] | None = None
    max_id: int = 0


class SellerRadar:
    def __init__(self, client, poller) -> None:
        self._client = client
        self._poller = poller
        self._watched: dict[str, _Watch] = {}
        self._seen: dict[int, OrderedDict[str, None]] = {}
        self._sizes: dict[int, set[str]] = {}
        self._brand_names: dict[int, set[str]] = {}
        self._paused_until = 0.0
        self._pause_streak = 0
        self._rules: list[Rule] = []
        self._rules_at = -1e9
        self._regulars_at = -1e9
        self._settings_at = -1e9
        self._enabled = True
        self._step = RADAR_STEP_SECONDS
        self._tasks: set[asyncio.Task] = set()
        self.early_hits = 0
        self.requests = 0
        self._early_sent: OrderedDict[str, float] = OrderedDict()  # item_id -> Zeit der Früh-Meldung
        self.leads: list[float] = []  # Vorsprung in s (Suche zeigte den Artikel erst so viel später)
        self._summary_at = time.monotonic()

    # -- what the normal search tells us -------------------------------------------

    def observe(self, filter_id: int, listings: list[ParsedListing], *, baseline: bool, is_fresh=None) -> None:
        """Nach jeder erfolgreichen Suche eines Filters: Größen/Marken lernen, und Verkäufer
        NEUER Artikel ("lädt gerade hoch") für 20 min in den Radar nehmen."""
        seen = self._seen.get(filter_id)
        if seen is None:
            seen = self._seen[filter_id] = OrderedDict()
            baseline = True  # erster Blick seit dem Start: nur merken
        sizes = self._sizes.setdefault(filter_id, set())
        brands = self._brand_names.setdefault(filter_id, set())
        for listing in listings:
            if listing.size and len(sizes) < 300:
                sizes.add(norm(listing.size))
            if listing.brand and len(brands) < 300:
                brands.add(norm(listing.brand))
            item_id = listing.vinted_item_id
            if item_id in seen:
                continue
            seen[item_id] = None
            early_at = self._early_sent.pop(item_id, None)
            if early_at is not None:
                lead = time.monotonic() - early_at
                self.leads = (self.leads + [lead])[-50:]
                logger.info("Verkäufer-Radar: Artikel %s erschien erst %.0f s später in der Vinted-Suche (Vorsprung)",
                            item_id, lead)
            if len(seen) > SEEN_PER_FILTER:
                seen.popitem(last=False)
            if baseline or not listing.seller_id:
                continue
            if is_fresh is not None and not is_fresh(item_id):
                continue
            host = (urlsplit(listing.url).hostname or "").lower()
            self.watch(listing.seller_id, host[4:] if host.startswith("www.") else (host or "vinted.de"))

    def watch(self, seller_id: str, domain: str, *, regular: bool = False) -> None:
        now = time.monotonic()
        entry = self._watched.get(seller_id)
        if entry is not None:
            if regular:
                if entry.until is not None and entry.until < now + REGULAR_REFRESH_SECONDS:
                    entry.until = None
                    entry.recheck = min(entry.recheck, REGULAR_RECHECK_SECONDS)
                return
            if entry.until is not None:
                entry.until = max(entry.until, now + FRESH_WATCH_SECONDS)
            entry.recheck = FRESH_RECHECK_SECONDS
            entry.next_due = min(entry.next_due, now + FRESH_RECHECK_SECONDS)
            return
        if len(self._watched) >= MAX_WATCHED:
            self._evict(now)
        self._watched[seller_id] = _Watch(
            domain=domain,
            until=None if regular else now + FRESH_WATCH_SECONDS,
            recheck=REGULAR_RECHECK_SECONDS if regular else FRESH_RECHECK_SECONDS,
            next_due=now,  # sofort: erster Abruf = Ausgangslage (was schon da ist, ist nicht neu)
        )

    def _evict(self, now: float) -> None:
        for sid in [s for s, w in self._watched.items() if w.until is not None and w.until < now]:
            del self._watched[sid]
        while len(self._watched) >= MAX_WATCHED:
            # zuerst die frischen, die am ehesten ablaufen; Stamm-Verkäufer zuletzt
            victim = min(self._watched, key=lambda s: self._watched[s].until or float("inf"))
            del self._watched[victim]

    @property
    def watched_count(self) -> int:
        return len(self._watched)

    # -- loop ----------------------------------------------------------------------------

    async def run(self) -> None:
        await asyncio.sleep(5)
        while not getattr(self._poller, "_stopping", False):
            await asyncio.sleep(self._step)
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Verkäufer-Radar: Fehler")
        for task in list(self._tasks):
            task.cancel()

    async def _load_settings(self, now: float) -> None:
        if now - self._settings_at < 30:
            return
        self._settings_at = now
        try:
            from config.runtime import get_override
            enabled = await get_override("seller_radar_enabled")
            step = await get_override("seller_radar_step_seconds")
        except Exception:
            return
        self._enabled = (enabled or "1").strip() not in ("0", "false", "aus", "off")
        self._step = max(MIN_STEP_SECONDS, _float(step) or RADAR_STEP_SECONDS)

    async def _tick(self) -> None:
        now = time.monotonic()
        await self._load_settings(now)
        if not self._enabled:
            return
        if now < self._paused_until or now < getattr(self._poller, "_blocked_until", 0.0):
            return
        await self._refresh_regulars(now)
        for sid in [s for s, w in self._watched.items() if w.until is not None and w.until < now]:
            del self._watched[sid]
        if not self._watched:
            return
        seller_id = min(self._watched, key=lambda s: self._watched[s].next_due)
        watch = self._watched[seller_id]
        if watch.next_due > now:
            return  # niemand fällig -> diese Runde keine Anfrage
        watch.next_due = now + watch.recheck
        self._log_summary(now)
        self.requests += 1
        try:
            items = await self._client.seller_wardrobe(seller_id, watch.domain)
        except VintedBlockedError as exc:
            self._pause(str(exc))
            return
        except Exception as exc:
            logger.info("Verkäufer-Radar: Kleiderschrank %s nicht geladen (%s: %s)", seller_id, type(exc).__name__, exc)
            return
        self._pause_streak = 0
        visible = [it for it in items if isinstance(it, dict) and it.get("id") is not None and not any(
            it.get(flag) for flag in ("is_draft", "is_hidden", "is_closed", "is_reserved", "is_processing"))]
        ids = {str(it["id"]) for it in visible}
        top = max((int(i) for i in ids if i.isdigit()), default=0)
        if watch.baseline is None:
            watch.baseline, watch.max_id = ids, top
            return
        new = [it for it in visible if str(it["id"]) not in watch.baseline and str(it["id"]).isdigit()
               and int(it["id"]) > watch.max_id]
        watch.baseline |= ids
        watch.max_id = max(watch.max_id, top)
        for raw in new:
            task = asyncio.create_task(self._handle_new(raw, watch.domain), name=f"radar-{raw.get('id')}")
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def _log_summary(self, now: float) -> None:
        if now - self._summary_at < 15 * 60:
            return
        self._summary_at = now
        lead = f", Vorsprung im Schnitt {sum(self.leads) / len(self.leads):.0f} s" if self.leads else ""
        logger.info("Verkäufer-Radar: %d Verkäufer im Blick, %d Abrufe, %d Früh-Treffer%s",
                    len(self._watched), self.requests, self.early_hits, lead)

    def _pause(self, reason: str) -> None:
        pause = min(PAUSE_START_SECONDS * 2 ** self._pause_streak, PAUSE_MAX_SECONDS)
        self._pause_streak += 1
        self._paused_until = time.monotonic() + pause
        logger.warning("Verkäufer-Radar: %s - Radar pausiert %.0f s (Suche läuft normal weiter)", reason, pause)

    async def _refresh_regulars(self, now: float) -> None:
        if now - self._regulars_at < REGULAR_REFRESH_SECONDS:
            return
        self._regulars_at = now
        since = datetime.utcnow() - timedelta(days=30)
        async with session_scope() as db:
            rows = (await db.execute(
                select(Listing.seller_id, Listing.url, func.count(Notification.id).label("hits"))
                .join(Notification, Notification.listing_id == Listing.id)
                .join(SearchFilter, SearchFilter.id == Notification.filter_id)
                .where(SearchFilter.is_active.is_(True), Notification.status == "sent",
                       Notification.sent_at >= since, Listing.seller_id.is_not(None))
                .group_by(Notification.filter_id, Listing.seller_id)
                .having(func.count(Notification.id) >= REGULAR_MIN_HITS)
                .order_by(func.count(Notification.id).desc())
                .limit(MAX_REGULARS)
            )).all()
        for seller_id, url, _hits in rows:
            host = (urlsplit(url or "").hostname or "").lower()
            self.watch(str(seller_id), host[4:] if host.startswith("www.") else (host or "vinted.de"), regular=True)
        if rows:
            logger.info("Verkäufer-Radar: %d Stamm-Verkäufer, %d insgesamt im Blick", len(rows), len(self._watched))

    async def _get_rules(self) -> list[Rule]:
        now = time.monotonic()
        if now - self._rules_at < RULES_CACHE_SECONDS:
            return self._rules
        rules: list[Rule] = []
        async with session_scope() as db:
            filters = (await db.execute(select(SearchFilter).where(SearchFilter.is_active.is_(True)))).scalars().all()
            for f in filters:
                build_text = getattr(self._poller, "_build_search_text", None)
                text = "" if (f.source_url or "").strip() or build_text is None else build_text(f)
                rule = build_rule(f, text)
                if rule is not None:
                    rules.append(rule)
        self._rules, self._rules_at = rules, now
        return rules

    # -- checking a new item --------------------------------------------------------------

    def prefilter(self, rule: Rule, listing: ParsedListing) -> bool:
        """Grobe Prüfung OHNE weitere Anfrage (nur Kleiderschrank-Daten)."""
        price = listing.price_amount
        if price is None:
            return False
        if rule.price_from is not None and price < rule.price_from:
            return False
        if rule.price_to is not None and price > rule.price_to:
            return False
        if rule.sizes:
            learned = self._sizes.get(rule.filter_id) or set()
            if not learned or norm(listing.size) not in learned:
                return False
        if rule.brands:
            learned = self._brand_names.get(rule.filter_id) or set()
            if learned and norm(listing.brand) not in learned:
                return False
        if rule.words:
            quick = norm(f"{listing.title} {listing.brand or ''}")
            if not any(word in quick for word in rule.words):
                return False
        return True

    @staticmethod
    def full_match(rule: Rule, listing: ParsedListing, details: dict) -> bool:
        """Genaue Prüfung mit der Artikelseite (Marke, Kategorie-Pfad, Beschreibung)."""
        if rule.catalogs and not set(details.get("catalog_ids") or []) & rule.catalogs:
            return False
        if rule.brands and str(details.get("brand_id") or "") not in rule.brands:
            return False
        if rule.words:
            haystack = norm(" ".join([listing.title or "", listing.brand or "", listing.description or "",
                                      " ".join(details.get("catalog_titles") or [])]))
            if not all(word in haystack for word in rule.words):
                return False
        return True

    async def _handle_new(self, raw: dict, domain: str) -> None:
        try:
            rules = [r for r in await self._get_rules() if r.domain == domain]
            candidates: list[tuple[Rule, ParsedListing]] = []
            for rule in rules:
                listing = parse_item(raw, country=rule.country)
                if listing is not None and self.prefilter(rule, listing):
                    candidates.append((rule, listing))
            if not candidates:
                return
            try:
                details = await self._client.item_details(candidates[0][1].url) or {}
            except VintedBlockedError as exc:
                self._pause(str(exc))
                return
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                # 06.12.: Artikelseite (noch) 404 oder Verbindung abgebrochen - kein Programmfehler,
                # die normale Suche meldet den Artikel kurz danach trotzdem.
                status = getattr(exc, "status", None)
                logger.info("Verkäufer-Radar: Artikelseite %s nicht geladen (%s) - normale Suche übernimmt",
                            raw.get("id"), f"HTTP {status}" if status else type(exc).__name__)
                return
            for rule, listing in candidates:
                self._poller._apply_details(listing, details)
                if not self.full_match(rule, listing, details):
                    continue
                listing.found_early = True
                listing.published_at = listing.published_at or datetime.now(timezone.utc)
                if await self._poller.deliver_early(rule.filter_id, listing, details):
                    self.early_hits += 1
                    self._early_sent[listing.vinted_item_id] = time.monotonic()
                    if len(self._early_sent) > 500:
                        self._early_sent.popitem(last=False)
                    logger.info("Verkäufer-Radar: Artikel %s für Filter %s VOR der Vinted-Suche gemeldet",
                                listing.vinted_item_id, rule.filter_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Verkäufer-Radar: Artikel %s nicht geprüft", raw.get("id"))
