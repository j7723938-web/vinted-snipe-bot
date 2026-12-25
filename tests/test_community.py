from datetime import datetime, timezone

from bot.community import is_void, normalize_user_settings, period_starts, summarize_profit
from bot.help import PAGES, page_embed


def _o(date, amount, status="Abgeschlossen"):
    return {"date": date, "price": {"amount": amount, "currency": "EUR"}, "status": status}


def test_settings_defaults_and_clean():
    s = normalize_user_settings(None)
    assert s == {"messages": False, "sold": False, "paused_filters": [], "private_channel_id": "",
                 "private_guild_id": ""}
    assert normalize_user_settings({"private_channel_id": 123, "private_guild_id": "x"})["private_channel_id"] == "123"
    assert normalize_user_settings({"private_guild_id": "x"})["private_guild_id"] == ""
    s = normalize_user_settings({"messages": 1, "paused_filters": [3, "x", "7"]})
    assert s["messages"] is True and s["sold"] is False and s["paused_filters"] == [3, 7]


def test_periods_january_wraps_to_december():
    p = period_starts(datetime(2027, 1, 15, 12, tzinfo=timezone.utc))
    assert p["last_month"][0] == datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert p["month"] == (datetime(2027, 1, 1, tzinfo=timezone.utc), datetime(2027, 2, 1, tzinfo=timezone.utc))
    assert p["year"][0] == datetime(2027, 1, 1, tzinfo=timezone.utc)


def test_profit_per_period():
    now = datetime(2026, 11, 19, 20, tzinfo=timezone.utc)
    sold = [_o("2026-11-02T10:00:00+01:00", 50), _o("2026-10-10T10:00:00Z", 30),
            _o("2026-11-03T10:00:00Z", 99, "Storniert"), _o("2025-12-31T10:00:00Z", 500)]
    bought = [_o("2026-11-01T09:00:00Z", 20), _o("2026-03-01T09:00:00Z", 10)]
    month, last, year = summarize_profit(sold, bought, now)
    assert (month.sold_sum, month.bought_sum, month.profit, month.skipped) == (50, 20, 30, 1)
    assert (last.sold_sum, last.bought_sum) == (30, 0)
    assert (year.sold_sum, year.bought_sum, year.profit) == (80, 30, 50)


def test_void_status():
    assert is_void({"status": "Erstattet"}) and is_void({"status": "Bestellung storniert"})
    assert not is_void({"status": "Abgeschlossen"})


def test_help_pages_fit_discord_limits():
    assert len(PAGES) <= 25
    for key in PAGES:
        e = page_embed(key)
        assert len(e.description) < 4096 and len(e.title) < 256


def test_commands_registered_with_valid_descriptions():
    from bot.client import NotifierBot

    bot = NotifierBot()
    names = {c.name for c in bot.tree.get_commands()}
    for n in ("help", "einstellungen", "filter_neu", "filter_liste", "gewinn", "setup", "konto", "admin"):
        assert n in names
    for gone in ("filter_pause", "filter_loeschen", "benachrichtigungen", "trends", "abholstelle", "trennen"):
        assert gone not in names          # 22.11.: in Menüs bzw. unter /admin
    for c in bot.tree.get_commands():
        assert 1 <= len(c.description) <= 100, c.name
    assert bot.activity is not None and bot.activity.name == "/help"


def test_admin_roles():
    from types import SimpleNamespace as NS

    from bot.permissions import has_admin_role

    perms = NS(administrator=False, manage_guild=False)
    guild = NS(owner_id=1)
    user = lambda uid, roles, p=perms: NS(id=uid, guild=guild, guild_permissions=p, roles=[NS(name=r) for r in roles])  # noqa: E731
    assert has_admin_role(user(1, []))                      # server owner
    assert has_admin_role(user(2, ["Owner"])) and has_admin_role(user(3, ["Server-Admin"]))
    assert has_admin_role(user(4, [], NS(administrator=True, manage_guild=False)))
    assert not has_admin_role(user(5, ["@everyone", "Member", "VIP"]))


def test_filter_number_is_per_user(monkeypatch):
    """Global database ids (#8) confused people - each user counts their own filters 1, 2, 3 ..."""
    import asyncio
    from types import SimpleNamespace

    import bot.community as cm

    async def fake_own(uid):
        return [SimpleNamespace(id=i) for i in {"a": [3, 8, 12], "b": [5]}[uid]]

    monkeypatch.setattr(cm, "own_filters", fake_own)
    assert asyncio.run(cm.filter_number("a", 8)) == 2
    assert asyncio.run(cm.filter_number("a", 12)) == 3
    assert asyncio.run(cm.filter_number("b", 5)) == 1
    assert asyncio.run(cm.filter_number("b", 8)) == 0
