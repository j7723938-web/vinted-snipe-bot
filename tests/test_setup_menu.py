"""/setup-Umbau: mehrere Vinted-Konten je Discord-Nutzer, wenige Befehle, Tutorial."""
import asyncio
from contextlib import asynccontextmanager

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import database.session as dbs
from database.session import Base
from scraper import account as acc


@pytest.fixture()
def registry(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with maker() as s:
            yield s
            await s.commit()

    monkeypatch.setattr(dbs, "session_scope", scope)
    overrides: dict = {}

    async def get_override(k):
        return overrides.get(k)

    async def set_override(k, v):
        overrides[k] = v

    import config.runtime as rt
    monkeypatch.setattr(rt, "get_override", get_override)
    monkeypatch.setattr(rt, "set_override", set_override)

    async def fake_link(self, *, refresh_token, access_token="", domain="vinted.de"):
        if refresh_token.startswith("bad"):
            raise acc.VintedAuthError("ungültig")
        user = refresh_token.split("-")[1]              # "tok-<vinted-user>-xxxxxxxx…"
        self._state = acc.AccountState(domain=domain, access_token="", refresh_token=refresh_token,
                                       linked_at=1.0, user_id=int(user), login=f"user{user}")
        await self._save()
        return self.status()

    monkeypatch.setattr(acc.VintedAccount, "link", fake_link)

    async def init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    asyncio.run(init())
    return acc.AccountRegistry(session=None), overrides


def _tok(user: int) -> str:
    return f"tok-{user}-" + "x" * 30


def test_several_accounts_and_switching(registry):
    reg, overrides = registry

    async def run():
        assert await reg.get("7") is None
        first = await reg.link("7", "kalle", refresh_token=_tok(1))
        assert first["key"] == "7"
        second = await reg.link("7", "kalle", refresh_token=_tok(2), new_slot=True)
        assert second["key"] == "7:2"
        # frisch hinzugefügtes Konto ist sofort aktiv
        assert (await reg.get("7")).status()["login"] == "user2"
        accounts = await reg.accounts("7")
        assert [a["key"] for a in accounts] == ["7", "7:2"] and accounts[1]["active"]
        await reg.set_active("7", "7")
        assert (await reg.get("7")).status()["login"] == "user1"
        assert overrides["vinted_active:7"] == "7"
        # exakter Schlüssel unabhängig vom aktiven
        assert (await reg.get_key("7:2")).status()["login"] == "user2"
        # fremdes Konto kann man nicht aktiv setzen
        with pytest.raises(acc.VintedAuthError):
            await reg.set_active("8", "7:2")
        # ohne new_slot wird das AKTIVE Konto ersetzt (neu verknüpfen)
        await reg.link("7", "kalle", refresh_token=_tok(3))
        assert sorted(a["login"] for a in await reg.accounts("7")) == ["user2", "user3"]
        # aktives Konto entfernt -> das nächste übernimmt
        await reg.unlink("7")
        assert (await reg.get("7")).status()["login"] == "user2"
        assert [a["key"] for a in await reg.accounts("7")] == ["7:2"]
        # andere Nutzer sind getrennt
        assert await reg.accounts("8") == []

    asyncio.run(run())


def test_same_vinted_account_twice_keeps_one_and_pickup_points(registry):
    reg, _ = registry

    async def run():
        await reg.link("7", "k", refresh_token=_tok(1))
        await reg.set_pickup_point("7", "de", {"label": "Kiosk"})
        await reg.link("7", "k", refresh_token=_tok(1) + "neu", new_slot=True)
        accounts = await reg.accounts("7")
        assert len(accounts) == 1 and accounts[0]["key"] == "7:2"
        assert (await reg.pickup_points("7"))["DE"]["label"] == "Kiosk"

    asyncio.run(run())


def test_pickup_points_fall_back_to_other_accounts(registry):
    reg, _ = registry

    async def run():
        await reg.link("7", "k", refresh_token=_tok(1))
        await reg.set_pickup_point("7", "DE", {"label": "Kiosk"})
        await reg.link("7", "k", refresh_token=_tok(2), new_slot=True)      # aktiv, ohne eigene Abholstelle
        assert (await reg.pickup_points("7"))["DE"]["label"] == "Kiosk"
        await reg.set_pickup_point("7", "FR", {"label": "Relais"})
        assert (await reg.pickup_points("7:2")).keys() == {"DE", "FR"}
        assert (await reg.pickup_points("7")).keys() == {"DE", "FR"}

    asyncio.run(run())


def test_account_limit(registry):
    reg, _ = registry

    async def run():
        await reg.link("7", "k", refresh_token=_tok(1))
        for n in range(2, acc.MAX_ACCOUNTS_PER_USER + 1):
            await reg.link("7", "k", refresh_token=_tok(n), new_slot=True)
        with pytest.raises(acc.VintedAuthError):
            await reg.link("7", "k", refresh_token=_tok(99), new_slot=True)

    asyncio.run(run())


# -- Befehle & Tutorial -----------------------------------------------------------

def test_few_commands_and_admin_group():
    from bot.client import NotifierBot

    async def make():
        return NotifierBot()

    bot = asyncio.run(make())
    names = {c.name for c in bot.tree.get_commands()}
    assert names == {"help", "setup", "konto", "einstellungen", "filter_neu", "filter_liste", "relist", "gewinn",
                     "verkaeufer_sperren", "admin"}
    admin = bot.tree.get_command("admin")
    assert admin.default_permissions.administrator
    assert {"tutorial", "funktion"} <= {c.name for c in admin.commands}


def test_tutorial_fits_discord_limits():
    from bot.tutorial import tutorial_embed

    embed = tutorial_embed()
    assert len(embed) < 6000 and all(len(f.value) <= 1024 for f in embed.fields)
    assert "/setup" in str(embed.to_dict())
