"""Frische Suche: Vinteds 2-Minuten-Zwischenspeicher mit gleichwertigen Schreibweisen umgehen.

Gemessen 23.11.2026 (Messskripte in /tmp, Ergebnisse in docs/SCRAPING_NOTES.md):

* Vinteds Suche (svc-catalogue) merkt sich das Ergebnis JEDER Suchanfrage ~120 s lang. Wer in
  der Zeit dieselbe Anfrage stellt, bekommt die alte Liste - darum erschienen neue Artikel nur
  "alle 2 Minuten". Der Takt gilt je Anfrage (andere Suche = anderer Zeitpunkt), nicht für ganz
  Vinted, und hängt NICHT an der Sitzung (anon_id) oder Domain.
* Gespeichert wird unter einer bereinigten Form der Anfrage: Reihenfolge der Parameter,
  ``per_page``, ``time``, ``30`` vs ``30.0`` oder leeres ``search_text`` ergeben DENSELBEN
  Speicherplatz. Ein anderer Zahlenwert (z. B. ``price_from=0.37``) oder eine andere Reihenfolge
  der Marken-IDs ist dagegen ein NEUER Speicherplatz - und der wird sofort frisch berechnet.
* Live-Test: dieselbe Ralph-Lauren-Suche mit ``price_from=0.46`` zeigte einen neuen Artikel 54 s
  bevor die normale Schreibweise ihn zeigte.

Darum fragt jeder Filter bei jeder Runde mit einem anderen, wirkungslosen Mindestpreis ab
(0,01-0,99 €; Vinteds kleinster Preis ist 1 €). Ein Wert wird erst wieder benutzt, wenn sein
Speicherplatz abgelaufen ist (> 130 s). Gleich viele Anfragen wie vorher, aber jede Antwort ist
aktuell statt bis zu 2 Minuten alt.

Hat der Filter selbst einen Mindestpreis P (> 1 €), wird knapp darunter gefragt (P-0,01 ... P-0,99)
und alles unter P danach wieder aussortiert.

Kein Umgehen des Bot-Schutzes (kein Proxy, keine IP-Wechsel, keine Fingerabdruck-Tricks):
dieselbe Verbindung, dieselbe Anzahl Anfragen, nur ein anderer, gültiger Filterwert.
Einstellung ``search_fresh`` ("0" = aus, dann wieder Sprach-Fächer wie vorher).
"""

from __future__ import annotations

import random
import time

VARIANTS = 99              # price_from = 0.01 ... 0.99 (bzw. P-0.01 ... P-0.99)
CACHE_TTL_SECONDS = 130.0  # Vinted hält ein Suchergebnis ~120 s (gemessen 117-126 s) + Puffer
NEUTRAL_MAX = 1.0          # Mindestpreise bis 1 € schließen nichts aus (kleinster Vinted-Preis)
# Schneller als alle 1,35 s je Filter reichen 99 Schreibweisen nicht für 130 s -> dann käme wieder ein
# gespeichertes (bis zu 99 s altes) Ergebnis. Der Poller hält diesen Abstand darum mindestens ein.
MIN_INTERVAL_SECONDS = CACHE_TTL_SECONDS / VARIANTS + 0.05


class FreshRotation:
    """Je Filter: welcher Variantenwert ist am längsten unbenutzt (= sein Zwischenspeicher abgelaufen)."""

    def __init__(self, variants: int = VARIANTS, ttl: float = CACHE_TTL_SECONDS) -> None:
        self._variants = variants
        self._ttl = ttl
        self._used: dict[object, dict[int, float]] = {}
        self.stats = {"fresh": 0, "reused": 0}

    def pick(self, key: object, now: float | None = None) -> int:
        """Zahl 1..variants. Bevorzugt Werte, die seit > ttl nicht benutzt wurden (zufällig, damit
        nicht alle Filter im Gleichschritt dieselben Werte nehmen); sonst den ältesten."""
        now = time.monotonic() if now is None else now
        used = self._used.setdefault(key, {})
        expired = [v for v in range(1, self._variants + 1) if now - used.get(v, -1e12) > self._ttl]
        if expired:
            value = random.choice(expired)
            self.stats["fresh"] += 1
        else:   # Abfrage-Abstand so klein, dass alle Werte noch gespeichert sind -> ältester
            value = min(used, key=used.get)
            self.stats["reused"] += 1
        used[value] = now
        return value


def apply_variant(params: list[tuple[str, str]], value: int) -> tuple[list[tuple[str, str]], float | None]:
    """Setzt ``price_from`` auf eine gleichwertige Schreibweise.

    Gibt (neue Parameter, echter Mindestpreis) zurück. Der echte Mindestpreis ist None, wenn
    nichts aussortiert werden muss, sonst müssen Artikel darunter verworfen werden."""
    original: float | None = None
    rest: list[tuple[str, str]] = []
    for key, val in params:
        if key == "price_from":
            try:
                original = float(val)
            except (TypeError, ValueError):
                original = None
            continue
        rest.append((key, val))
    if original is None or original <= NEUTRAL_MAX:
        new_from, enforce = value / 100, None
    else:
        new_from, enforce = max(0.0, original - value / 100), original
    return rest + [("price_from", f"{new_from:.2f}")], enforce


def drop_below(items: list[dict], min_price: float | None) -> list[dict]:
    """Artikel unter dem echten Mindestpreis aussortieren (nur nötig, wenn knapp darunter gefragt wurde)."""
    if min_price is None:
        return items
    out = []
    for item in items:
        price = item.get("price")
        amount = price.get("amount") if isinstance(price, dict) else price
        try:
            if amount is not None and float(amount) < min_price - 1e-9:
                continue
        except (TypeError, ValueError):
            pass
        out.append(item)
    return out
