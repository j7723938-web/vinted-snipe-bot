"""Die Admin-Seite der Hilfe sehen nur Admins."""
import asyncio

from bot.help import HelpSelect


def _values(admin):
    async def make():
        return [o.value for o in HelpSelect("start", admin).options]
    return asyncio.run(make())


def test_help_hides_admin_page_for_members():
    assert "markt" not in _values(False)
    assert "markt" in _values(True)
    assert "filter" in _values(False)
