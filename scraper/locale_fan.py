"""Sprach-Fächer: dieselbe Suche abwechselnd mit verschiedenen Vinted-Sprachen (Locale) abfragen.

Gemessen 22.11.2026 (tools: /tmp-Messskripte, Ergebnisse in CLAUDE.md):
* Vinteds Suche schaltet neue Artikel nur alle ~120 s frei - aber nicht für alle Sprachen
  gleichzeitig. Mit "de-AT", "fr-FR", "nl-NL" tauchten 10 von 17 neuen Artikeln mehr als 30 s
  früher auf als mit "de-DE" (Median 56 s, bis 112 s = ein ganzer Takt).
* Die Domain ist egal (alle 21 Länder liefern mit gleicher Sprache dasselbe), nur die Sprache zählt.
* Andere Sprachen zeigen aber auch FREMDE Artikel (anderer Markt), die in der deutschen Suche
  nie erscheinen. Darum zählt ein Treffer aus einer fremden Sprache nur, wenn sein Verkäufer aus
  einem Land kommt, das auch in der eigenen Suche vorkommt (eigenes Land sofort, andere Länder
  erst nach 3 echten Treffern aus der eigenen Suche - wird automatisch gelernt).

Es gibt KEINE zusätzlichen Anfragen: der Filter fragt im gleichen Takt wie bisher ab,
nur die Sprache wechselt nach Plan (Standard "de,at,de,fr,de,nl" = eigene Sprache jede 2. Runde).
Einstellung ``search_locale_plan`` (Komma-Liste von Ländercodes; "0"/"aus" = abgeschaltet).
"""

from __future__ import annotations

import time
from collections import OrderedDict

DEFAULT_PLAN = "de,at,de,fr,de,nl"
LEARN_MIN_HITS = 3
SETTINGS_TTL = 60.0
MAX_TRACKED = 5000


class LocaleFan:
    def __init__(self) -> None:
        self._index: dict[int, int] = {}
        self._plan: list[str] = DEFAULT_PLAN.split(",")
        self._plan_at = 0.0
        self._seen_countries: dict[str, dict[str, int]] = {}   # eigenes Land -> Verkäuferland -> Treffer
        self.secondary_ids: OrderedDict[str, str] = OrderedDict()  # Artikel aus fremder Sprache -> Sprache
        self.stats = {"secondary_polls": 0, "secondary_hits": 0, "rejected": 0}
        self.sent_at: dict[str, float] = {}     # Artikel -> wann über fremde Sprache gemeldet
        self.leads: list[float] = []            # Vorsprung in s, sobald die eigene Suche ihn zeigt

    async def load_plan(self) -> list[str]:
        now = time.monotonic()
        if now - self._plan_at < SETTINGS_TTL:
            return self._plan
        self._plan_at = now
        try:
            from config.runtime import get_override

            raw = await get_override("search_locale_plan")
        except Exception:  # noqa: BLE001
            raw = None
        self._plan = parse_plan(raw)
        return self._plan

    def next_locale(self, filter_id: int, own_country: str, plan: list[str]) -> str | None:
        """Ländercode der Sprache für diese Runde; None = eigene Sprache (wie bisher)."""
        if not plan:
            return None
        i = self._index.get(filter_id, 0)
        self._index[filter_id] = (i + 1) % len(plan)
        code = plan[i % len(plan)]
        own = (own_country or "de").lower()
        return None if code == own else code

    def learn(self, own_country: str, seller_country: str | None) -> None:
        """Verkäuferland eines Treffers aus der EIGENEN Suche merken."""
        if not seller_country:
            return
        own = (own_country or "de").lower()
        bucket = self._seen_countries.setdefault(own, {})
        key = seller_country.lower()
        bucket[key] = bucket.get(key, 0) + 1

    def allowed(self, own_country: str, seller_country: str | None) -> bool:
        if not seller_country:
            return False
        own = (own_country or "de").lower()
        key = seller_country.lower()
        return key == own or self._seen_countries.get(own, {}).get(key, 0) >= LEARN_MIN_HITS

    def mark_secondary(self, item_id: str, locale: str) -> None:
        self.secondary_ids[item_id] = locale
        self.sent_at[item_id] = time.monotonic()
        if len(self.sent_at) > MAX_TRACKED:
            self.sent_at.clear()
        while len(self.secondary_ids) > MAX_TRACKED:
            self.secondary_ids.popitem(last=False)


    def seen_in_own_search(self, item_ids) -> list[tuple[str, float, str]]:
        """Artikel, die jetzt auch die eigene Suche zeigt -> (id, Vorsprung s, Sprache)."""
        out = []
        now = time.monotonic()
        for item_id in item_ids:
            t = self.sent_at.pop(item_id, None)
            if t is not None:
                lead = now - t
                self.leads = (self.leads + [lead])[-100:]
                out.append((item_id, lead, self.secondary_ids.get(item_id, "?")))
        return out


def parse_plan(raw: str | None) -> list[str]:
    if raw is None:
        raw = DEFAULT_PLAN
    raw = raw.strip().lower()
    if raw in ("", "0", "aus", "off", "false"):
        return []
    return [p.strip() for p in raw.split(",") if p.strip()]

