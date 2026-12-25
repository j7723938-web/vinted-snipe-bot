"""
The heart of the monitoring loop: one independent asyncio task per active
filter, all sharing one aiohttp connection pool and a bounded semaphore so
`max_concurrent_searches` is enforced across the whole app, not per filter.

Key design decisions worth knowing about:

- **First poll of a new filter is a silent baseline.** Whatever already
  matches gets recorded as "seen" but is NOT sent to Discord - otherwise
  activating a filter with broad criteria would instantly blast dozens of
  old listings into your channel. Only listings that show up on the *next*
  poll onward are genuinely new and get notified.
- **Deduplication is per (filter, listing) pair**, not just per listing -
  the same item can legitimately match two different filters, and both
  should be notified independently.
- **Filter changes take effect on the very next cycle** - each cycle
  re-reads the filter row from the DB, so editing criteria or pausing a
  filter from the dashboard doesn't require restarting anything.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Protocol
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from config import get_settings
from database.models import Listing, Notification, SearchFilter
from database.session import session_scope
from filters.matcher import FilterMatcher
from filters.schemas import ParsedListing
from scraper import seller_blocks
from scraper.fresh_search import MIN_INTERVAL_SECONDS as FRESH_MIN_INTERVAL_SECONDS
from scraper.locale_fan import LocaleFan
from scraper.parser import parse_items
from scraper.seller_radar import SellerRadar
from scraper.vinted_client import VintedBlockedError, VintedClient

# Artikel-/Verkäuferseite gedrosselt: so lange (s) darf die Ergänzung einer Treffer-Nachricht warten
DETAIL_RETRY_MAX_WAIT = 200

logger = logging.getLogger("scraper.poller")

# Hard floor (user decision 13.11.2026: 1 second, was 5).
MIN_POLL_INTERVAL_SECONDS = 1.0
# When Vinted answers 403/429, ALL filters pause together (they share one IP):
# 10 s, 20 s, 40 s ... up to 5 min. Hammering on during a block only makes it last longer.
BLOCK_PAUSE_START_SECONDS = 10.0
BLOCK_PAUSE_MAX_SECONDS = 300.0
# After a longer outage (no internet, Vinted blocked, Pi off) the first
# successful search would report hours/days of old listings as "new" and
# flood Discord. Gaps longer than this are only recorded as seen.
CATCH_UP_LIMIT_SECONDS = 10 * 60
DISCORD_NOT_READY_ERROR = "Discord-Bot nicht verbunden"
# Pro Schub höchstens so viele Artikel-/Verkäuferseiten nachladen (sonst HTTP 429 von Vinted).
MAX_DETAILS_PER_BATCH = 8
LOOP_LAG_WARN_SECONDS = 0.2
# Frische Suche (scraper/fresh_search.py): so viele Sperren in diesem Zeitraum -> 1 h normale Suche
FRESH_BLOCK_LIMIT = 3
FRESH_BLOCK_WINDOW = 30 * 60
FRESH_OFF_SECONDS = 60 * 60


class NotifierProtocol(Protocol):
    async def send_new_listing(
        self, listing: ParsedListing, search_filter: SearchFilter, db_listing_id: int
    ) -> str | None:
        """Send a Discord notification for a newly matched listing.

        `db_listing_id` is our internal `Listing.id` (already persisted by
        the time this is called) - needed so the "Save" button can encode
        which row to bookmark. Returns the Discord message id on success.
        Should raise on failure (the poller catches this, marks the
        notification as failed, and keeps going - one bad send never stops
        the loop).
        """
        ...


class _SeenCache:
    """Tiny in-memory LRU used purely as a fast-path to avoid a DB round trip
    for pairs we *just* processed this session. The database (via the unique
    constraint on Notification/Listing) remains the source of truth, so this
    cache can be wrong/empty after a restart without breaking correctness."""

    def __init__(self, maxsize: int) -> None:
        self._maxsize = maxsize
        self._data: OrderedDict[str, None] = OrderedDict()

    def __contains__(self, key: str) -> bool:
        return key in self._data

    def add(self, key: str) -> None:
        self._data[key] = None
        self._data.move_to_end(key)
        if len(self._data) > self._maxsize:
            self._data.popitem(last=False)


def _start_block_sampler(service) -> None:
    """Thread: hängt die Ereignisschleife > 0,3 s, merkt er sich die eigenen Code-Zeilen im Aufrufstapel
    (z. B. "scraper/vinted_client.py:230 _extract"). So sieht man im Log, was bremst."""
    import sys
    import threading
    import traceback

    main_id = threading.get_ident()
    loop = asyncio.get_running_loop()
    service._heartbeat = time.monotonic()
    service._block_where = ""

    def run() -> None:
        while not service._stopping:
            time.sleep(0.1)
            if time.monotonic() - service._heartbeat < 0.3 or service._block_where:
                continue
            frame = sys._current_frames().get(main_id)
            if frame is None:
                continue
            ours = [f for f in traceback.extract_stack(frame)
                    if "/app/" in f.filename and "site-packages" not in f.filename]
            if ours:
                where = " <- ".join(
                    f"{f.filename.split('/app/')[-1]}:{f.lineno} {f.name}" for f in reversed(ours[-3:]))
                last = traceback.extract_stack(frame)[-1]
                if last.filename != ours[-1].filename:     # die eigentliche Rechenstelle (Bibliothek) dazu
                    where += f" [in {last.filename.split('/')[-1]}:{last.lineno} {last.name}]"
                try:                                       # Dashboard-Anfrage? -> Pfad nennen
                    from backend.auth import session as _sess

                    if getattr(_sess, "CURRENT_PATH", "") and "session.py" in where:
                        where += f" (Dashboard {_sess.CURRENT_PATH})"
                except Exception:  # noqa: BLE001
                    pass
                service._block_where = where
            else:
                last = traceback.extract_stack(frame)[-1]
                where = f"{last.filename.split('/')[-1]}:{last.lineno} {last.name}"
                # Datenbank (SQLAlchemy) läuft in einem eigenen Stapel -> laufende Aufgabe dazu nennen
                try:
                    task = asyncio.tasks._current_tasks.get(loop)  # noqa: SLF001
                    if task is not None:
                        coros = [f for f in task.get_stack(limit=12) if "/app/" in f.f_code.co_filename]
                        if coros:
                            f = coros[-1]
                            where += (f" <- {f.f_code.co_filename.split('/app/')[-1]}:{f.f_lineno} "
                                      f"{f.f_code.co_name} (Aufgabe {task.get_name()})")
                except Exception:  # noqa: BLE001
                    pass
                service._block_where = where

    threading.Thread(target=run, name="block-sampler", daemon=True).start()


class PollerService:
    def __init__(self, client: VintedClient, notifier: NotifierProtocol, buyer=None) -> None:
        self._client = client
        self._notifier = notifier
        self._buyer = buyer  # scraper.buyer.BuyerService | None
        self._sending = 0      # gerade laufende Discord-Sendungen (Ergänzung wartet darauf)
        self._background: set[asyncio.Task] = set()  # message enrichment, never awaited by the poll loop
        self._details_semaphore = asyncio.Semaphore(8)
        self._settings = get_settings()
        self._semaphore = asyncio.Semaphore(self._settings.max_concurrent_searches)
        self._seen_cache = _SeenCache(self._settings.seen_listings_cache_size)
        self._tasks: dict[int, asyncio.Task] = {}
        self._stopping = False
        self._last_success: dict[int, float] = {}  # filter_id -> monotonic time of last successful search
        self._blocked_until = 0.0   # monotonic time; global pause after 403/429
        self._block_streak = 0
        # Kanal + Artikel schon gemeldet (zwei Filter, die in denselben Kanal posten -> nur einmal)
        self._channel_seen = _SeenCache(maxsize=20000)
        self._query_sig: dict[int, tuple] = {}       # filter_id -> Suchkriterien beim letzten Poll
        # Verkäufer-Radar: neue Artikel direkt im Kleiderschrank, bis zu 2 min vor der Suche
        self._radar = SellerRadar(client, self) if hasattr(client, "seller_wardrobe") else None
        self._fan = LocaleFan()                 # Sprach-Fächer: andere Vinted-Sprachen zeigen Artikel oft früher
        self._primary_max: dict[int, int] = {}  # Filter -> neueste Artikel-ID aus der eigenen Sprache
        self._fresh_on = True                   # Frische Suche (scraper/fresh_search.py), Einstellung search_fresh
        self._fresh_at = -1e9
        self._fresh_blocks: list[float] = []    # Sperren (403/429) während der Frischen Suche
        self._fresh_off_until = 0.0
        self._fresh_summary_at = time.monotonic() - 14 * 60   # erste Zusammenfassung ~1 min nach dem Start
        self._stale_count = 0                   # nicht gemeldete alte (hochgeschobene) Artikel

    # -- lifecycle ---------------------------------------------------------

    async def _seed_id_clock(self) -> None:
        """Nummern-Uhr (veraltete Artikel erkennen) sofort nach dem Start mit den letzten 2 h aus der DB füllen."""
        clock = getattr(self._client, "id_clock", None)
        if clock is None:
            return
        try:
            since = datetime.utcnow() - timedelta(hours=2)
            async with session_scope() as db:
                rows = (await db.execute(
                    select(Listing.first_seen_at, Listing.vinted_item_id).where(Listing.first_seen_at >= since))).all()
            points = []
            for seen_at, item_id in rows:
                try:
                    points.append((seen_at.replace(tzinfo=timezone.utc).timestamp(), int(item_id)))
                except (TypeError, ValueError, AttributeError):
                    continue
            clock.seed(points)
            rate = clock.rate()
            logger.info("Nummern-Uhr: %d Punkte aus der DB, Vinted vergibt gerade ~%s Artikel-Nummern/min",
                        len(points), f"{rate:.0f}" if rate else "?")
        except Exception:  # noqa: BLE001 - ohne Startwerte misst die Uhr eben selbst
            logger.exception("Nummern-Uhr: Startwerte nicht geladen")

    async def _load_stale_limit(self) -> None:
        if not hasattr(self._client, "stale_max_minutes"):
            return
        try:
            from config.runtime import get_override
            raw = await get_override("stale_max_minutes")
            value = float(raw) if raw not in (None, "") else None
        except (TypeError, ValueError):
            value = None
        except Exception:  # noqa: BLE001
            return
        from scraper.vinted_client import STALE_MAX_MINUTES
        self._client.stale_max_minutes = max(5.0, value) if value else STALE_MAX_MINUTES

    def _note_stale(self, filter_id: int, listing: ParsedListing) -> None:
        age = getattr(self._client, "item_age_minutes", lambda _i: None)(listing.vinted_item_id)
        self._stale_count += 1
        logger.info("Filter %s: Artikel %s nicht gemeldet - ~%s min alt (hochgeschoben/reaktiviert, kein neuer Artikel)",
                    filter_id, listing.vinted_item_id, f"{age:.0f}" if age is not None else "?")

    async def start(self) -> None:
        await self._seed_id_clock()
        async with session_scope() as db:
            result = await db.execute(select(SearchFilter.id).where(SearchFilter.is_active.is_(True)))
            filter_ids = list(result.scalars().all())
        from config.runtime import get_poll_interval_seconds

        base = max(MIN_POLL_INTERVAL_SECONDS, float(await get_poll_interval_seconds()))
        # Filter im gleichmäßigen Abstand starten statt im Gleichtakt: gleich viele Anfragen,
        # aber ein neuer Artikel wird im Schnitt früher gefunden (Wartezeit ≈ Intervall / Filterzahl).
        for index, filter_id in enumerate(filter_ids):
            await self.start_filter(filter_id, initial_delay=base * index / max(1, len(filter_ids)))
        logger.info("Poller started with %d active filter(s)", len(filter_ids))
        watchdog = asyncio.create_task(self._watch_loop_lag(), name="poll-loop-lag")
        self._background.add(watchdog)
        watchdog.add_done_callback(self._background.discard)
        if self._radar is not None:
            radar = asyncio.create_task(self._radar.run(), name="seller-radar")
            self._background.add(radar)
            radar.add_done_callback(self._background.discard)

    async def _watch_loop_lag(self) -> None:
        """Meldet, wenn die Ereignisschleife blockiert ist (dann warten Suche UND Discord).
        Ein kleiner Wächter-Thread schreibt dabei auf, WELCHE Code-Zeile gerade blockiert."""
        loop = asyncio.get_running_loop()
        last_log = 0.0
        _start_block_sampler(self)
        while not self._stopping:
            before = loop.time()
            await asyncio.sleep(0.25)
            self._heartbeat = time.monotonic()
            lag = loop.time() - before - 0.25
            if lag > LOOP_LAG_WARN_SECONDS and loop.time() - last_log > 30:
                last_log = loop.time()
                where = getattr(self, "_block_where", "") or "?"
                logger.info("Programm war %.0f ms blockiert (Treffer verzögern sich) - Ursache: %s", lag * 1000, where)
            self._block_where = ""

    async def stop_all(self) -> None:
        self._stopping = True
        for task in [*self._tasks.values(), *self._background]:
            task.cancel()
        if self._background:
            await asyncio.gather(*self._background, return_exceptions=True)
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()

    async def start_filter(self, filter_id: int, initial_delay: float = 0.0) -> None:
        existing = self._tasks.get(filter_id)
        if existing and not existing.done():
            return
        self._tasks[filter_id] = asyncio.create_task(
            self._run_filter_loop(filter_id, initial_delay), name=f"poll-filter-{filter_id}"
        )

    async def stop_filter(self, filter_id: int) -> None:
        task = self._tasks.pop(filter_id, None)
        self._query_sig.pop(filter_id, None)
        if task:
            task.cancel()

    @property
    def active_task_count(self) -> int:
        return sum(1 for t in self._tasks.values() if not t.done())

    # -- polling loop --------------------------------------------------------

    async def _run_filter_loop(self, filter_id: int, initial_delay: float = 0.0) -> None:
        from config.runtime import get_poll_interval_seconds

        loop = asyncio.get_running_loop()
        if initial_delay > 0:
            await asyncio.sleep(initial_delay)
        while not self._stopping:
            started = loop.time()
            try:
                await self._poll_once(filter_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unhandled error polling filter %s", filter_id)

            floor = MIN_POLL_INTERVAL_SECONDS
            if self._fresh_on and time.monotonic() >= self._fresh_off_until:
                floor = max(floor, FRESH_MIN_INTERVAL_SECONDS)   # sonst reichen die Schreibweisen nicht (fresh_search.py)
            base_interval = max(floor, float(await get_poll_interval_seconds()))
            # Jitter at most 20 % of the interval, so 5 s stays ~5 s instead of drifting to 13 s.
            max_jitter = min(float(self._settings.poll_jitter_seconds), base_interval * 0.2)
            interval = max(floor, base_interval + random.uniform(-max_jitter, max_jitter))
            # Fixed cadence: time spent polling/sending counts towards the interval
            # (but never closer than the 1 s floor between two request starts).
            elapsed = loop.time() - started
            await asyncio.sleep(max(floor - elapsed, interval - elapsed, 0.0))

    async def _poll_once(self, filter_id: int) -> None:
        clock = asyncio.get_running_loop().time
        t_start = clock()
        async with session_scope() as db:
            search_filter = await db.get(SearchFilter, filter_id)
            if search_filter is None or not search_filter.is_active:
                await self.stop_filter(filter_id)
                return
            # "First poll" = no successful search ever. last_polled_at is also set by
            # FAILED polls, so a filter whose link never worked (e.g. pasted twice)
            # would otherwise send every current result as "new" once it works.
            has_baseline = (await db.execute(
                select(Notification.id).where(Notification.filter_id == filter_id).limit(1))).first() is not None
            is_first_poll = search_filter.last_polled_at is None or not has_baseline
            last_ok = self._last_success.get(filter_id)
            if last_ok is not None:
                gap_too_long = asyncio.get_running_loop().time() - last_ok > CATCH_UP_LIMIT_SECONDS
            else:  # first poll since (re)start: trust the DB only if the last poll was fine and recent
                # "Discord not connected yet" right after a restart is not a search outage.
                search_failed = bool(search_filter.last_error) and not search_filter.last_error.startswith(
                    DISCORD_NOT_READY_ERROR)
                gap_too_long = (
                    search_failed
                    or search_filter.last_polled_at is None
                    or datetime.utcnow() - search_filter.last_polled_at > timedelta(seconds=CATCH_UP_LIMIT_SECONDS)
                )
            country = search_filter.country
            price_min, price_max = search_filter.price_min, search_filter.price_max
            order = search_filter.sort
            source_url = search_filter.source_url or ""
            search_text = "" if source_url else self._build_search_text(search_filter)
            # Filter bearbeitet (neuer Link/neue Suche)? Dann sind die jetzigen Treffer der neuen
            # Suche nicht "neu" - nur als gesehen merken, sonst kommt eine Flut alter Inserate.
            signature = (country, price_min, price_max, order, source_url, search_text, repr([
                getattr(search_filter, f, None) for f in (
                    "brands", "categories", "sizes", "conditions", "colors", "materials",
                    "keywords", "excluded_keywords", "shipping", "language")]))
            previous_sig = self._query_sig.get(filter_id)
            criteria_changed = previous_sig is not None and previous_sig != signature

        # Don't consume listings while Discord is unreachable - they would be
        # marked as seen and never delivered. Wait for the bot instead.
        is_ready = getattr(self._notifier, "is_ready", None)
        if not is_first_poll and is_ready is not None and not is_ready():
            await self._record_poll_result(filter_id, error=f"{DISCORD_NOT_READY_ERROR} - Bot-Token in den Einstellungen prüfen")
            return

        if asyncio.get_running_loop().time() < self._blocked_until:
            return  # Vinted pause after a block - see _note_blocked
        # Sprach-Fächer: jede 2. Runde mit anderer Vinted-Sprache (gleiche Anzahl Anfragen wie bisher).
        # Nicht bei Erst-Abfrage/Pause/geänderter Suche - dann zählt nur die eigene Sprache als "gesehen".
        # 23.11.: Frische Suche (scraper/fresh_search.py) - jede Runde eine andere, gleichwertige Schreibweise,
        # damit Vinted kein bis zu 2 min altes Ergebnis aus dem Zwischenspeicher liefert. Dann ist der
        # Sprach-Fächer überflüssig (die eigene Sprache ist schon aktuell) und bleibt aus.
        fresh = hasattr(self._client, "fresh") and await self._fresh_enabled()
        await self._load_stale_limit()
        locale_cc = None
        if (not fresh and not (is_first_poll or criteria_changed or gap_too_long)
                and filter_id in self._primary_max):
            locale_cc = self._fan.next_locale(filter_id, country, await self._fan.load_plan())
        t_db_read = clock()
        async with self._semaphore:
            t_search = clock()
            try:
                raw_items = await self._client.search(
                    country=country,
                    search_text=search_text,
                    price_from=price_min,
                    price_to=price_max,
                    order=order,
                    source_url=source_url,
                    **({"locale_country": locale_cc} if locale_cc else {}),
                    **({"fresh_key": filter_id} if fresh else {}),
                )
            except VintedBlockedError as exc:
                if self._quiet_pause(exc):      # Sperr-Ruhe: gar nicht erst gesendet, still bis zum Ende warten
                    await self._record_poll_result(filter_id, error=str(exc))
                    return
                pause = self._note_blocked()
                logger.warning("Filter %s: %s - alle Filter pausieren %.0f s", filter_id, exc, pause)
                if fresh:
                    self._fresh_note_block()
                await self._record_poll_result(filter_id, error=f"{exc} (Pause {pause:.0f} s)")
                return
            except Exception as exc:  # network errors, timeouts, unexpected payloads
                logger.warning("Filter %s: search failed (%s: %s)", filter_id, type(exc).__name__, exc)
                await self._record_poll_result(filter_id, error=f"{type(exc).__name__}: {exc}")
                return

        t_found = clock()
        self._last_success[filter_id] = t_found
        if fresh and time.monotonic() - self._fresh_summary_at > 15 * 60:
            self._fresh_summary_at = time.monotonic()
            st = self._client.fresh.stats
            logger.info("Frische Suche aktiv: %d Abfragen mit eigener Schreibweise (immer aktuell), %d mussten eine "
                        "noch gespeicherte nehmen (Abfrage-Abstand zu klein)", st["fresh"], st["reused"])
            rate = getattr(getattr(self._client, "id_clock", None), "rate", lambda: None)()
            logger.info("Veraltete Artikel: %d hochgeschobene/alte Treffer nicht gemeldet (Grenze %.0f min, "
                        "Vinted vergibt ~%s Nummern/min)", self._stale_count,
                        getattr(self._client, "stale_max_minutes", 0), f"{rate:.0f}" if rate else "?")
        self._query_sig[filter_id] = signature
        if criteria_changed:
            logger.info("Filter %s: Suche geändert - aktuelle Treffer nur als gesehen markiert", filter_id)
        self._block_streak = 0
        notify = not (is_first_poll or gap_too_long or criteria_changed)
        if gap_too_long and not is_first_poll:
            logger.info("Filter %s: längere Pause - aktuelle Treffer nur als gesehen markiert (keine Flut)", filter_id)

        parsed_listings = parse_items(raw_items, country=country)
        if locale_cc:
            await self._handle_secondary(filter_id, parsed_listings, locale_cc, country, t_search)
            return
        for item_id, lead, loc in self._fan.seen_in_own_search(l.vinted_item_id for l in parsed_listings):
            logger.info("Sprach-Fächer: Artikel %s erschien erst %.0f s später in der eigenen Suche "
                        "(Vorsprung über '%s')", item_id, lead, loc)
        try:
            newest = max(int(listing.vinted_item_id) for listing in parsed_listings)
            self._primary_max[filter_id] = max(self._primary_max.get(filter_id, 0), newest)
        except (ValueError, TypeError):
            pass
        is_fresh = getattr(self._client, "is_fresh", lambda _id: True)
        if self._radar is not None:
            self._radar.observe(filter_id, parsed_listings, baseline=not notify, is_fresh=is_fresh)

        # Phase 1: register matches in ONE short transaction (no network I/O).
        pending: list[tuple[int, int, ParsedListing]] = []
        match_count = 0
        created = [0]  # new (filter, listing) pairs this poll -> total_matches
        blocks = await seller_blocks.snapshot()
        async with session_scope() as db:
            search_filter = await db.get(SearchFilter, filter_id)
            if search_filter is None:
                return
            for listing in parsed_listings:
                if not FilterMatcher.matches(listing, search_filter):
                    continue
                match_count += 1
                # Gesperrter Verkäufer (für alle oder vom Filter-Besitzer): nur als gesehen merken.
                blocked = blocks.blocked(getattr(listing, "seller_id", None), getattr(search_filter, "discord_owner_id", ""))
                # Old listings pushed back to the top (id far below the newest) are not news.
                stale = not is_fresh(listing.vinted_item_id)
                entry = await self._register_match(
                    db, listing, search_filter,
                    notify=notify and not blocked and not stale, created=created,
                    on_skip_stale=(lambda l=listing: self._note_stale(filter_id, l)) if (notify and stale) else None)
                if entry is not None:
                    pending.append(entry)
            filter_snapshot = search_filter

        # Autobuy starts *before* the Discord send - every second counts.
        autobuy_tasks = self._start_autobuy(pending, filter_snapshot) if pending else []

        # Phase 2: talk to Discord with NO database transaction open, so the
        # dashboard (delete/edit/toggle) is never blocked by slow sends.
        if pending:
            sent_started = clock()
            await self._deliver(pending, filter_snapshot)
            done = clock()
            # Wo bleibt die Zeit? DB lesen | auf freien Platz warten | Vinted-Suche | Prüfen+Speichern | Discord
            logger.info(
                "Filter %s: %d neue(r) Treffer -> Discord in %.0f ms (DB %.0f · Warten %.0f · Suche %.0f · "
                "Prüfen %.0f ms)", filter_id, len(pending), (done - sent_started) * 1000,
                (t_db_read - t_start) * 1000, (t_search - t_db_read) * 1000, (t_found - t_search) * 1000,
                (sent_started - t_found) * 1000)
        for listing, task in autobuy_tasks:
            try:
                result = await task
                send = getattr(self._notifier, "send_autobuy_result", None)
                if send is not None:
                    await send(listing, filter_snapshot, result)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Autobuy-Meldung für Artikel %s fehlgeschlagen", listing.vinted_item_id)

        await self._record_poll_result(filter_id, match_count=match_count, new_count=created[0])

    async def _handle_secondary(self, filter_id: int, parsed: list, locale_cc: str, country: str,
                                t_search: float) -> None:
        """Treffer aus einer fremden Vinted-Sprache (scraper/locale_fan.py): nur wirklich neue Artikel
        (neuer als alles aus der eigenen Sprache), nur Verkäufer aus Ländern der eigenen Suche."""
        fan = self._fan
        fan.stats["secondary_polls"] += 1
        newest_own = self._primary_max.get(filter_id, 0)
        is_fresh = getattr(self._client, "is_fresh", lambda _id: True)
        blocks = await seller_blocks.snapshot()
        async with session_scope() as db:
            search_filter = await db.get(SearchFilter, filter_id)
            if search_filter is None or not search_filter.is_active:
                return
            owner = getattr(search_filter, "discord_owner_id", "")
            candidates = []
            for listing in parsed:
                try:
                    item_no = int(listing.vinted_item_id)
                except (TypeError, ValueError):
                    continue
                if item_no <= newest_own or f"{filter_id}:{listing.vinted_item_id}" in self._seen_cache:
                    continue
                if not is_fresh(listing.vinted_item_id) or blocks.blocked(listing.seller_id, owner):
                    continue
                if FilterMatcher.matches(listing, search_filter):
                    candidates.append(listing)
            filter_snapshot = search_filter
        if not candidates:
            return
        fetch = getattr(self._client, "seller_details", None)
        if fetch is None:
            return
        host = urlsplit(candidates[0].url).hostname or ""
        domain = host[4:] if host.startswith("www.") else (host or "vinted.de")

        async def check(listing):
            if not listing.seller_id:
                return listing, None
            try:
                async with self._details_semaphore:
                    details = await asyncio.wait_for(fetch(listing.seller_id, domain), 5)
            except Exception:  # noqa: BLE001 - unklar -> lieber auf die eigene Suche warten
                return listing, None
            return listing, details or {}

        accepted = []
        for listing, details in await asyncio.gather(*(check(c) for c in candidates[:6])):
            seller_country = (details or {}).get("seller_country")
            if details is not None and fan.allowed(country, seller_country):
                listing.seller_country = listing.seller_country or seller_country
                listing.found_early = True
                accepted.append(listing)
            else:
                fan.stats["rejected"] += 1
        if not accepted:
            return
        pending = []
        async with session_scope() as db:
            search_filter = await db.get(SearchFilter, filter_id)
            if search_filter is None:
                return
            created = [0]
            for listing in accepted:
                entry = await self._register_match(db, listing, search_filter, notify=True, created=created)
                if entry is not None:
                    pending.append(entry)
                    fan.mark_secondary(listing.vinted_item_id, locale_cc)
            if created[0]:
                search_filter.total_matches = (search_filter.total_matches or 0) + created[0]
            filter_snapshot = search_filter
        if not pending:
            return
        fan.stats["secondary_hits"] += len(pending)
        autobuy_tasks = self._start_autobuy(pending, filter_snapshot)
        started = asyncio.get_running_loop().time()
        await self._deliver(pending, filter_snapshot)
        logger.info("Filter %s: %d Treffer über Sprache '%s' VOR der eigenen Suche -> Discord in %.0f ms "
                    "(Suche+Prüfen %.0f ms)", filter_id, len(pending), locale_cc,
                    (asyncio.get_running_loop().time() - started) * 1000, (started - t_search) * 1000)
        for item, task in autobuy_tasks:
            try:
                result = await task
                send = getattr(self._notifier, "send_autobuy_result", None)
                if send is not None:
                    await send(item, filter_snapshot, result)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Autobuy-Meldung für Artikel %s fehlgeschlagen", item.vinted_item_id)

    async def deliver_early(self, filter_id: int, listing: ParsedListing, details: dict | None = None) -> bool:
        """Vom Verkäufer-Radar: ein Artikel, den Vinteds Suche noch gar nicht zeigt.
        Gleiche Regeln wie ein normaler Treffer (Dashboard-Kriterien, nur einmal je Filter
        und Kanal, Autobuy-Regeln). True = gemeldet."""
        is_ready = getattr(self._notifier, "is_ready", None)
        if is_ready is not None and not is_ready():
            return False
        if filter_id not in self._last_success:  # Filter hat seit dem Start noch nicht gesucht
            return False
        blocks = await seller_blocks.snapshot()
        async with session_scope() as db:
            search_filter = await db.get(SearchFilter, filter_id)
            if search_filter is None or not search_filter.is_active or search_filter.last_polled_at is None:
                return False
            if not FilterMatcher.matches(listing, search_filter):
                return False
            if blocks.blocked(getattr(listing, "seller_id", None), getattr(search_filter, "discord_owner_id", "")):
                return False  # gesperrter Verkäufer - die normale Suche merkt ihn nur als gesehen
            created = [0]
            entry = await self._register_match(db, listing, search_filter, notify=True, created=created)
            if created[0]:
                search_filter.total_matches = (search_filter.total_matches or 0) + created[0]
            filter_snapshot = search_filter
        if entry is None:
            return False
        pending = [entry]
        autobuy_tasks = self._start_autobuy(pending, filter_snapshot)
        started = asyncio.get_running_loop().time()
        await self._deliver(pending, filter_snapshot, known_details={listing.vinted_item_id: details or {}})
        logger.info("Filter %s: Früh-Treffer (Verkäufer-Radar) -> Discord in %.0f ms", filter_id,
                    (asyncio.get_running_loop().time() - started) * 1000)
        for item, task in autobuy_tasks:
            try:
                result = await task
                send = getattr(self._notifier, "send_autobuy_result", None)
                if send is not None:
                    await send(item, filter_snapshot, result)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Autobuy-Meldung für Artikel %s fehlgeschlagen", item.vinted_item_id)
        return True

    def _fresh_note_block(self) -> None:
        """Sicherheitsnetz: sperrt Vinted mehrmals kurz hintereinander, während die Frische Suche läuft,
        1 h lang wieder die normale Suche (mit Sprach-Fächer) benutzen."""
        now = time.monotonic()
        if self._fresh_blocks and now - self._fresh_blocks[-1] < 10:
            return   # mehrere gleichzeitige Anfragen = EINE Sperre
        self._fresh_blocks = [t for t in self._fresh_blocks if now - t < FRESH_BLOCK_WINDOW] + [now]
        if len(self._fresh_blocks) >= FRESH_BLOCK_LIMIT and now >= self._fresh_off_until:
            self._fresh_off_until = now + FRESH_OFF_SECONDS
            self._fresh_blocks.clear()
            logger.warning("Frische Suche: %d Sperren in %d min - 1 h lang normale Suche", FRESH_BLOCK_LIMIT,
                           FRESH_BLOCK_WINDOW // 60)

    async def _fresh_enabled(self) -> bool:
        """Einstellung ``search_fresh`` (Standard an, "0" = aus), 60 s zwischengespeichert."""
        now = time.monotonic()
        if now < self._fresh_off_until:
            return False
        if now - self._fresh_at < 60:
            return self._fresh_on
        self._fresh_at = now
        try:
            from config.runtime import get_override

            raw = await get_override("search_fresh")
        except Exception:  # noqa: BLE001
            raw = None
        self._fresh_on = (raw or "1").strip().lower() not in ("0", "aus", "off", "false")
        return self._fresh_on

    def _quiet_pause(self, exc: Exception) -> bool:
        """True bei Sperr-Ruhe (scraper/block_guard.py): alle Filter warten bis zum Ende der Ruhe,
        nur EINE Log-Zeile je Pause statt einer Warnung je Filter alle 5 min."""
        from scraper.block_guard import VintedQuiet, get_guard
        if not isinstance(exc, VintedQuiet):
            return False
        now = asyncio.get_running_loop().time()
        if now >= self._blocked_until:
            left = get_guard().status()["quiet_left_s"]
            pause = max(60.0, left + random.uniform(5.0, 30.0))
            self._blocked_until = now + pause
            if left > 0:
                logger.info("Sperr-Ruhe: Suche pausiert %.0f min (%s)", pause / 60, exc)
        return True

    def _note_blocked(self) -> float:
        now = asyncio.get_running_loop().time()
        if now < self._blocked_until:  # another filter already started this pause
            return self._blocked_until - now
        pause = min(BLOCK_PAUSE_START_SECONDS * 2 ** self._block_streak, BLOCK_PAUSE_MAX_SECONDS)
        self._block_streak += 1
        self._blocked_until = now + pause
        return pause

    def _start_autobuy(self, pending, search_filter: SearchFilter) -> list:
        buyer = self._buyer
        owner = (search_filter.autobuy_discord_user_id or "").strip()
        if buyer is None or not search_filter.autobuy_enabled or search_filter.autobuy_max_price is None or not owner:
            return []
        tasks = []
        for _notification_id, db_listing_id, listing in pending:
            price = listing.total_price if listing.total_price is not None else listing.price_amount
            if price is None or price > search_filter.autobuy_max_price:
                continue
            # Seller country (for the saved pickup point) is looked up in
            # parallel and only awaited after the checkout already exists.
            country_task = asyncio.create_task(self._seller_country(listing))
            task = asyncio.create_task(
                buyer.prepare_checkout(
                    discord_user_id=owner, vinted_item_id=listing.vinted_item_id, seller_id=listing.seller_id,
                    mode="auto", seller_country=country_task, listing_id=db_listing_id,
                    filter_id=search_filter.id, price_amount=listing.price_amount,
                ),
                name=f"autobuy-{listing.vinted_item_id}",
            )
            tasks.append((listing, task))
        return tasks

    async def _seller_country(self, listing: ParsedListing) -> str | None:
        fetch = getattr(self._client, "seller_details", None)
        if fetch is None or not listing.seller_id:
            return None
        host = urlsplit(listing.url).hostname or ""
        try:
            details = await fetch(listing.seller_id, host[4:] if host.startswith("www.") else "vinted.de")
        except Exception:
            return None
        if details.get("seller_country") and not listing.seller_country:
            listing.seller_country = details["seller_country"]
        return details.get("seller_country")

    @staticmethod
    def _build_search_text(search_filter: SearchFilter) -> str:
        """A coarse, best-effort server-side narrowing hint. The *authoritative*
        filtering happens client-side in FilterMatcher against every dimension -
        this just reduces how much irrelevant data we pull down per request."""
        if search_filter.keywords:
            return " ".join(search_filter.keywords)
        if search_filter.brands:
            return search_filter.brands[0]
        return ""

    async def _register_match(
        self, db, listing: ParsedListing, search_filter: SearchFilter, *, notify: bool,
        created: list[int] | None = None, on_skip_stale=None,
    ) -> tuple[int, int, ParsedListing] | None:
        """Creates Listing/Notification rows. Returns (notification_id,
        db_listing_id, listing) if the listing still has to be sent."""
        cache_key = f"{search_filter.id}:{listing.vinted_item_id}"
        if cache_key in self._seen_cache:
            return None

        db_listing = await self._get_or_create_listing(db, listing)

        existing = await db.execute(
            select(Notification.id).where(
                Notification.listing_id == db_listing.id,
                Notification.filter_id == search_filter.id,
            )
        )
        if existing.scalar_one_or_none() is not None:
            self._seen_cache.add(cache_key)
            return None

        if notify and await self._already_in_channel(db, db_listing.id, listing.vinted_item_id, search_filter):
            notify = False  # anderer Filter hat ihn schon in denselben Kanal geschickt
        if on_skip_stale is not None:
            on_skip_stale()  # nur bei wirklich neuem (Filter, Artikel)-Paar ins Log
        notification = Notification(
            listing_id=db_listing.id, filter_id=search_filter.id,
            status="pending" if notify else "baseline",
        )
        db.add(notification)
        await db.flush()
        self._seen_cache.add(cache_key)
        if created is not None:
            created[0] += 1
        if not notify:
            return None
        return notification.id, db_listing.id, listing

    async def _already_in_channel(self, db, db_listing_id: int, item_id: str, search_filter: SearchFilter) -> bool:
        """True, wenn derselbe Artikel schon über einen anderen Filter in diesen Kanal ging.
        Erst der Speicher (sofort, auch wenn zwei Filter gleichzeitig fragen), dann die DB (nach Neustart)."""
        channel = (search_filter.discord_channel_id or "").strip() or "default"
        key = f"{channel}:{item_id}"
        if key in self._channel_seen:
            return True
        self._channel_seen.add(key)
        other = (await db.execute(
            select(Notification.id).join(SearchFilter, SearchFilter.id == Notification.filter_id).where(
                Notification.listing_id == db_listing_id,
                Notification.filter_id != search_filter.id,
                Notification.status.in_(("pending", "sent")),
                func.coalesce(SearchFilter.discord_channel_id, "") == (search_filter.discord_channel_id or ""),
            ).limit(1)
        )).scalar_one_or_none()
        return other is not None

    async def _fetch_details(self, listing: ParsedListing, known: dict | None = None) -> dict:
        """Item page (description, upload age) + seller profile (country, avatar),
        both fetched in parallel. Failures just mean fewer details.
        ``known`` = Artikelseite schon geladen (Verkäufer-Radar) -> nicht noch einmal holen."""
        item_fetch = None if known is not None else getattr(self._client, "item_details", None)
        seller_fetch = getattr(self._client, "seller_details", None)
        host = urlsplit(listing.url).hostname or ""
        domain = host[4:] if host.startswith("www.") else (host or "vinted.de")

        async def guarded(coro_factory, what: str) -> dict:
            # 23.11.: bei kurzer Vinted-Drosselung nicht sofort aufgeben, sondern (außerhalb des
            # Semaphors) die Pause abwarten und EINMAL neu versuchen - die Nachricht wird dann später ergänzt.
            for attempt in (1, 2):
                try:
                    async with self._details_semaphore:
                        return await coro_factory() or {}
                except asyncio.CancelledError:
                    raise
                except VintedBlockedError as exc:
                    left = getattr(self._client, "details_pause_left", lambda: 0.0)()
                    if attempt == 1 and 0 < left <= DETAIL_RETRY_MAX_WAIT:
                        await asyncio.sleep(left + random.uniform(1.0, 6.0))
                        continue
                    logger.info("%s für Artikel %s nicht geladen: %s", what, listing.vinted_item_id, exc)
                    return {}
                except Exception as exc:
                    logger.info("%s für Artikel %s nicht geladen: %s", what, listing.vinted_item_id, exc)
                    return {}
            return {}

        jobs = []
        if item_fetch is not None and listing.url:
            jobs.append(guarded(lambda: item_fetch(listing.url), "Details"))
        if seller_fetch is not None and listing.seller_id:
            jobs.append(guarded(lambda: seller_fetch(listing.seller_id, domain), "Verkäufer"))
        merged: dict = dict(known or {})
        for part in await asyncio.gather(*jobs):
            for k, v in part.items():
                if v is not None and k not in merged:
                    merged[k] = v
        return merged

    @staticmethod
    def _apply_details(listing: ParsedListing, details: dict) -> bool:
        """Merges item-page details into the listing. Returns True if something changed."""
        changed = False
        more_images = details.get("image_urls") or []
        if len(more_images) > len(getattr(listing, "all_image_urls", None) or []):
            listing.all_image_urls = list(more_images[:12])  # Fake-Check: Etiketten sind oft auf späteren Fotos
        if len(more_images) > len(listing.image_urls):
            listing.image_urls = more_images[:4]  # search only returns the main photo
            changed = True
        if details.get("description") and not listing.description:
            listing.description = details["description"]
            changed = True
        age = details.get("upload_age_seconds")
        # Vinted only gives minute precision ("4 Min."); for very fresh items
        # the time we first saw it is more exact, so only override when older.
        if age is not None and age >= 120:
            listing.published_at = datetime.now(timezone.utc) - timedelta(seconds=age)
            changed = True
        for key in ("seller_rating", "seller_reviews_count", "seller_login", "color", "seller_country", "seller_photo_url"):
            if details.get(key) is not None and getattr(listing, key) is None:
                setattr(listing, key, details[key])
                changed = True
        return changed

    async def _deliver(self, pending: list[tuple[int, int, ParsedListing]], search_filter: SearchFilter,
                       known_details: dict[str, dict] | None = None) -> None:
        """Sends pending notifications immediately, then edits each message
        once description/upload time from the item page are in (so fetching
        details never delays the alert)."""
        now = datetime.now(timezone.utc)
        # Discord lässt pro Kanal nur ~5 Nachrichten je 5 s durch: bei vielen Treffern auf einmal
        # kommen die günstigsten zuerst (die besten Deals warten nicht hinter 30 anderen).
        pending = sorted(pending, key=lambda entry: self._sort_price(entry[2]))
        for _n, _d, listing in pending:
            if listing.published_at is None:
                listing.published_at = now  # first seen ≈ upload time (newest-first polling)
            if known_details and listing.vinted_item_id in known_details:   # Radar: Artikelseite schon da
                self._apply_details(listing, known_details[listing.vinted_item_id])

        outcomes: list[tuple[int, str, str | None, str | None]] = []
        sent: list[tuple[str, int, ParsedListing]] = []

        async def send_one(notification_id: int, db_listing_id: int, listing: ParsedListing) -> None:
            self._sending += 1
            try:
                started = asyncio.get_running_loop().time()
                message_id = await self._notifier.send_new_listing(listing, search_filter, db_listing_id)
                took_ms = (asyncio.get_running_loop().time() - started) * 1000
                if took_ms > 500:  # Fehlersuche: wo bleibt die Zeit?
                    logger.info("Artikel %s: Discord-Antwort erst nach %.0f ms", listing.vinted_item_id, took_ms)
                outcomes.append((notification_id, "sent", message_id, None))
                if message_id:
                    sent.append((message_id, db_listing_id, listing))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Discord notification failed for item %s (filter %s): %s",
                    listing.vinted_item_id, search_filter.id, exc,
                )
                outcomes.append((notification_id, "failed", None, str(exc)[:500]))
            finally:
                self._sending -= 1

        # Gleichzeitig senden (günstigste zuerst gestartet). 23.11.: Artikel-/Verkäuferseiten (bis ~2,5 MB je
        # Treffer) werden erst NACH dem Senden geladen - vorher teilten sie sich Leitung und Rechenzeit mit
        # dem Discord-Versand, obwohl sie nur für die spätere Ergänzung der Nachricht gebraucht werden.
        await asyncio.gather(*(send_one(n, d, l) for n, d, l in pending))

        for index, (message_id, db_listing_id, listing) in enumerate(sent):
            if known_details and listing.vinted_item_id in known_details:
                task = asyncio.create_task(self._fetch_details(listing, known=known_details[listing.vinted_item_id]))
            elif index < MAX_DETAILS_PER_BATCH:
                task = asyncio.create_task(self._fetch_details(listing))
            else:  # zu viele Detailseiten auf einmal -> Vinted drosselt (429) auch alle anderen Filter
                task = asyncio.create_task(asyncio.sleep(0, result={}))
            # Details (Beschreibung, Upload-Zeit, Verkäufer) kommen per Bearbeiten im Hintergrund dazu.
            bg = asyncio.create_task(self._enrich(message_id, db_listing_id, listing, task, search_filter))
            self._background.add(bg)
            bg.add_done_callback(self._background.discard)

        async with session_scope() as db:
            for notification_id, status, message_id, error in outcomes:
                notification = await db.get(Notification, notification_id)
                if notification is None:  # filter deleted meanwhile
                    continue
                notification.status = status
                notification.discord_message_id = message_id
                notification.error = error

    @staticmethod
    def _sort_price(listing: ParsedListing) -> float:
        price = listing.total_price if listing.total_price is not None else listing.price_amount
        return float(price) if price is not None else float("inf")

    async def _wait_quiet(self, max_wait: float = 5.0) -> None:
        """Wartet, bis gerade keine Treffer-Nachricht gesendet wird (höchstens max_wait Sekunden)."""
        loop = asyncio.get_running_loop()
        until = loop.time() + max_wait
        while self._sending > 0 and loop.time() < until:
            await asyncio.sleep(0.05)

    async def _enrich(self, message_id: str, db_listing_id: int, listing: ParsedListing,
                      details_task: asyncio.Task, search_filter: SearchFilter) -> None:
        try:
            changed = self._apply_details(listing, await details_task)
            if not getattr(listing, "found_early", False):  # Länder der eigenen Suche lernen (Sprach-Fächer)
                self._fan.learn(getattr(search_filter, "country", "de"), listing.seller_country)
            await self._wait_quiet()   # Ergänzung nie, während Treffer an Discord gehen
            update = getattr(self._notifier, "update_listing_message", None)
            if changed and update is not None:
                await update(message_id, listing, search_filter, db_listing_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.info("Nachricht %s nicht ergänzt: %s", message_id, exc)

    @staticmethod
    async def _get_or_create_listing(db, listing: ParsedListing) -> Listing:
        result = await db.execute(
            select(Listing).where(
                Listing.vinted_item_id == listing.vinted_item_id,
                Listing.country == listing.country,
            )
        )
        existing = result.scalar_one_or_none()
        if existing is not None:
            return existing

        db_listing = Listing(
            vinted_item_id=listing.vinted_item_id,
            country=listing.country,
            title=listing.title,
            url=listing.url,
            price_amount=listing.price_amount,
            price_currency=listing.price_currency,
            brand=listing.brand,
            size=listing.size,
            condition=listing.condition,
            seller_id=listing.seller_id,
            seller_login=listing.seller_login,
            seller_rating=listing.seller_rating,
            seller_reviews_count=listing.seller_reviews_count,
            seller_url=listing.seller_url,
            shipping_price=listing.shipping_price,
            image_urls=listing.image_urls,
            published_at=listing.published_at,
        )
        # Zwei Filter können denselben Artikel gleichzeitig finden (eigene DB-Sitzungen) -> der zweite
        # bekam UNIQUE-Fehler und die ganze Filter-Runde brach ab. Jetzt: Sicherungspunkt + vorhandenen nehmen.
        try:
            async with db.begin_nested():
                db.add(db_listing)
                await db.flush()
        except IntegrityError:
            result = await db.execute(
                select(Listing).where(
                    Listing.vinted_item_id == listing.vinted_item_id,
                    Listing.country == listing.country,
                )
            )
            existing = result.scalar_one_or_none()
            if existing is None:
                raise
            return existing
        return db_listing

    async def _record_poll_result(self, filter_id: int, *, match_count: int = 0, new_count: int = 0,
                                  error: str | None = None) -> None:
        async with session_scope() as db:
            search_filter = await db.get(SearchFilter, filter_id)
            if search_filter is None:
                return
            search_filter.last_polled_at = datetime.utcnow()
            search_filter.last_match_count = match_count
            search_filter.total_matches = (search_filter.total_matches or 0) + new_count
            search_filter.last_error = error
