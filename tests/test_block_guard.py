"""Sperr-Ruhe (20.12.2026): bei Vinted-Sperre stundenlang keine Anfragen, dann genau ein Test."""
import asyncio
import logging

import pytest

from scraper.account import VintedApiError
from scraper.block_guard import BlockGuard, QuietLogFilter, VintedQuiet, is_vinted_host
from scraper.vinted_client import VintedBlockedError


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def _guard(tmp_path=None):
    c = Clock()
    return BlockGuard(path=(tmp_path / "g.json") if tmp_path else None, clock=c), c


def _block(g, n=5):
    for _ in range(n):
        g.after("api.vinted.de", 403)


def test_hosts():
    assert is_vinted_host("www.vinted.de") and is_vinted_host("api.vinted.fr") and is_vinted_host("www.vinted.co.uk")
    assert not is_vinted_host("images1.vinted.net") and not is_vinted_host("ollama") and not is_vinted_host(None)
    assert not is_vinted_host("geo.captcha-delivery.com")


def test_single_403s_do_not_trigger():
    g, _ = _guard()
    for _ in range(4):
        g.after("www.vinted.de", 403)
    g.after("www.vinted.de", 200)            # normale Antwort setzt zurück
    for _ in range(4):
        g.after("www.vinted.de", 403)
    assert not g.status()["active"]
    g.before("www.vinted.de")                # geht durch


def test_quiet_blocks_everything_then_one_probe():
    g, c = _guard()
    _block(g)
    st = g.status()
    assert st["active"] and st["quiet"] and 4 * 3600 - 5 <= st["quiet_left_s"] <= 4 * 3600
    with pytest.raises(VintedQuiet):
        g.before("api.vinted.de")
    g.before("discord.com")                  # andere Dienste unberührt
    g.before("images1.vinted.net")
    c.t += 4 * 3600 + 1
    g.before("api.vinted.de")                # genau EINE Test-Anfrage
    with pytest.raises(VintedQuiet):
        g.before("www.vinted.de")            # zweite wartet auf das Ergebnis
    g.after("api.vinted.de", 403)            # Test gescheitert -> 8 h
    st = g.status()
    assert st["quiet"] and st["failed_probes"] == 1 and st["quiet_left_s"] > 7.9 * 3600


def test_steps_cap_at_24h():
    g, c = _guard()
    _block(g)
    for _ in range(6):
        c.t += g.status()["quiet_left_s"] + 1
        g.before("api.vinted.de")
        g.after("api.vinted.de", 403)
    assert 23.9 * 3600 < g.status()["quiet_left_s"] <= 24 * 3600


def test_probe_success_ends_block_and_pushes():
    pushes = []

    async def notify(title, text):
        pushes.append(title)

    async def run():
        g, c = _guard()
        g.notify = notify
        _block(g)
        c.t += 4 * 3600 + 1
        g.before("www.vinted.de")
        g.after("www.vinted.de", 200)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return g

    g = asyncio.run(run())
    assert not g.status()["active"]
    g.before("www.vinted.de")
    assert len(pushes) == 2 and "vorbei" in pushes[1]


def test_hanging_probe_allows_next_after_timeout():
    g, c = _guard()
    _block(g)
    c.t += 4 * 3600 + 1
    g.before("api.vinted.de")                # Test hängt (keine Antwort)
    c.t += 121
    g.before("api.vinted.de")                # nächster darf testen


def test_429_during_probe_is_not_a_failure():
    g, c = _guard()
    _block(g)
    c.t += 4 * 3600 + 1
    g.before("api.vinted.de")
    g.after("api.vinted.de", 429)
    assert g.status()["failed_probes"] == 0 and not g.status()["quiet"]
    g.before("api.vinted.de")                # nächster Test sofort erlaubt


def test_state_survives_restart(tmp_path):
    g, c = _guard(tmp_path)
    _block(g)
    g2 = BlockGuard(path=tmp_path / "g.json", clock=c)
    assert g2.status()["quiet"]
    with pytest.raises(VintedQuiet):
        g2.before("www.vinted.de")


def test_resume_now(tmp_path):
    g, _ = _guard(tmp_path)
    _block(g)
    g.resume_now()
    g.before("www.vinted.de")                # Test-Anfrage sofort


def test_quiet_error_fits_existing_handlers():
    e = VintedQuiet("Sperr-Ruhe bis 12:00")
    assert isinstance(e, VintedBlockedError) and isinstance(e, VintedApiError) and e.status == 403
    from scraper.managed_accounts import _vinted_message
    assert _vinted_message(e).startswith("Sperr-Ruhe")


def test_trace_config_blocks_real_session():
    import aiohttp

    async def run():
        g, _ = _guard()
        _block(g)
        async with aiohttp.ClientSession(trace_configs=[g.trace_config()]) as s:
            with pytest.raises(VintedQuiet):
                async with s.get("https://www.vinted.de/"):
                    pass

    asyncio.run(run())


def test_log_filter_rate_limits_per_logger():
    f = QuietLogFilter(every=1800)

    def rec(name, msg):
        return logging.LogRecord(name, logging.WARNING, __file__, 1, msg, None, None)

    assert f.filter(rec("scraper.account_watch", "Inbox nicht geladen: Sperr-Ruhe bis 12:00"))
    r = rec("scraper.account_watch", "Inbox nicht geladen: Sperr-Ruhe bis 12:00")
    assert not f.filter(r) and not f.filter(r)       # gleiche Entscheidung an allen Handlern
    assert f.filter(rec("scraper.account", "Sperr-Ruhe ..."))       # anderer Logger
    assert f.filter(rec("scraper.account_watch", "etwas anderes"))
    assert f.filter(rec("scraper.block_guard", "Sperr-Ruhe: ..."))  # Wächter selbst immer
