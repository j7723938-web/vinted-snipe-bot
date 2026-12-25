"""Verkäufer sperren: für alle (Admin) oder nur für die eigenen Filter."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database.models import Listing
from database.session import Base
from scraper import seller_blocks as sb


def test_snapshot_rules():
    snap = sb.BlockSnapshot({"": frozenset({"1"}), "u7": frozenset({"2"})})
    assert snap.blocked("1", "")            # für alle gesperrt -> auch Dashboard-Filter
    assert snap.blocked("1", "u9")          # ... und fremde Community-Filter
    assert snap.blocked("2", "u7")          # persönlich gesperrt im eigenen Filter
    assert not snap.blocked("2", "u9")      # gilt NICHT für andere Nutzer
    assert not snap.blocked("2", "")        # und nicht für Dashboard-/gemeinsame Filter
    assert not snap.blocked(None, "u7") and not snap.blocked("3", "u7")


def _db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with maker() as s:
            yield s
            await s.commit()

    monkeypatch.setattr(sb, "session_scope", scope)
    sb.invalidate()
    return engine, scope


def test_block_unblock_roundtrip(monkeypatch):
    engine, scope = _db(monkeypatch)

    async def run():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with scope() as db:
            db.add(Listing(vinted_item_id="55", title="t", url="u", seller_id="123", seller_login="Kalle"))
        assert await sb.resolve_seller("kalle") == ("123", "Kalle")
        assert await sb.resolve_seller("https://www.vinted.de/member/999-fritz?x=1") == ("999", "fritz")
        assert await sb.resolve_seller("unbekannt") is None

        assert await sb.block("123", "Kalle", "u7", "u7") is True
        assert await sb.block("123", "Kalle", "u7", "u7") is False   # schon drin
        assert await sb.block("999", "fritz", "", "admin") is True
        snap = await sb.snapshot()
        assert snap.blocked("123", "u7") and not snap.blocked("123", "u8") and snap.blocked("999", "u8")

        entry = await sb.find_block("KALLE", "u7")
        assert entry is not None and await sb.unblock(entry.seller_id, "u7")
        assert not (await sb.snapshot()).blocked("123", "u7")        # Cache wurde geleert
        assert [r.seller_login for r in await sb.list_blocks("")] == ["fritz"]

    asyncio.run(run())


def test_hit_has_block_button():
    from bot.embeds import build_view

    listing = SimpleNamespace(seller_id="123", seller_url="https://www.vinted.de/member/123", url="https://x")
    view = build_view(listing, SimpleNamespace(id=4, language="de"), 77)
    ids = [getattr(i, "custom_id", None) for i in view.children]
    assert "block_seller:77:4" in ids
