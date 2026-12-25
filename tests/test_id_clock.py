"""Nummern-Uhr: veraltete (hochgeschobene) Artikel aus der Artikel-Nummer erkennen."""
from scraper.vinted_client import IdClock, VintedClient


def _clock(rate_per_min: float, minutes: int = 30) -> IdClock:
    clock = IdClock()
    t0 = 1_000_000.0
    for m in range(minutes + 1):
        clock.note(int(10_000_000_000 + rate_per_min * m), now=t0 + m * 60)
    return clock


def test_rate_and_age():
    clock = _clock(5000)
    assert abs(clock.rate() - 5000) < 50
    newest = clock.max_id
    assert clock.age_minutes(newest) == 0
    assert abs(clock.age_minutes(newest - 5000 * 45) - 45) < 1


def test_unknown_rate_uses_lenient_fallback():
    clock = IdClock()
    clock.note(10_000_000_000, now=1.0)
    assert clock.rate() is None
    # 300k Abstand mit Ersatzrate 20k/min = 15 min -> noch frisch
    assert clock.age_minutes(10_000_000_000 - 300_000) == 15


def test_seed_from_db_points():
    clock = IdClock()
    import time
    now = time.time()
    clock.seed([(now - 600 + i * 30, 10_000_000_000 + i * 3000) for i in range(21)])
    assert clock.rate() is not None and 5000 < clock.rate() < 7000


def test_client_is_fresh_uses_clock():
    client = VintedClient.__new__(VintedClient)
    client.id_clock = _clock(2500)        # Nacht: wenig Nummern je Minute
    client.max_item_id = client.id_clock.max_id
    client.stale_max_minutes = 30
    newest = client.id_clock.max_id
    assert client.is_fresh(newest - 2500 * 10)        # 10 min
    assert not client.is_fresh(newest - 2500 * 60)    # 1 h - früher erst ab 3 Mio. (= 20 h nachts) erkannt
    assert client.is_recent(newest - 2500 * 60)       # Marktdaten nehmen ihn trotzdem
    assert client.is_fresh("kaputt")
