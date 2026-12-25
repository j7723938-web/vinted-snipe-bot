"""Private Treffer-Kanäle der Community (bot/private_channels.py)."""
from types import SimpleNamespace

from bot.private_channels import channel_name


def test_channel_name_slug():
    assert channel_name(SimpleNamespace(name="Max Müller_99", id=1)) == "treffer-max-mueller_99"
    assert channel_name(SimpleNamespace(name="!!!", id=42)) == "treffer-42"
    assert len(channel_name(SimpleNamespace(name="x" * 200, id=1))) <= 100
