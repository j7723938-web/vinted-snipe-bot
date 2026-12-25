"""Vinted-Hinweise (Gekauft!, Versendet ...) vs. Nachrichten von Personen + Push-Meldungen (03.12.2026)."""
from scraper.account_watch import message_event, normalize_settings
from scraper.managed_accounts import _inbox_is_offer, _inbox_status_text, _message_kind


def test_message_kind():
    assert _message_kind("message") == "message"
    assert _message_kind("status_message") == "status"
    assert _message_kind("action_message") == "status"
    assert _message_kind("") == "message"


def test_inbox_offer_and_status():
    assert _inbox_is_offer({"message_type": "legacy_last_message"}, "10,00 €")
    assert _inbox_is_offer({}, "anna hat dein Angebot angenommen.")
    assert not _inbox_is_offer({}, "Passt sie?")
    c = {"statuses": [{"status_text": "Verkauft"}], "nudges": [{"nudge_text": "Packen & verschicken"}]}
    assert _inbox_status_text(c) == "Verkauft · Packen & verschicken"


def test_message_event_kinds():
    base = {"id": "c", "other_user": {"login": "tom"}, "title": "Jeans"}
    assert message_event({**base, "is_offer": True, "last_message": "10,00 €"}, 1, "K").kind == "offer"
    ev = message_event({**base, "is_system": True, "status_text": "Versendet"}, 1, "K")
    assert ev.kind == "vinted" and "Versendet" in ev.title
    assert message_event({**base, "last_message": "Hi"}, 1, "K").kind == "message"


def test_settings_topic():
    s = normalize_settings({"ntfy_topic": "bad topic!"})
    assert s["ntfy_topic"] == "" and s["ntfy"] is True and s["offers"] is True
    assert normalize_settings({"ntfy_topic": "vinted-abc12345"})["ntfy_topic"] == "vinted-abc12345"
