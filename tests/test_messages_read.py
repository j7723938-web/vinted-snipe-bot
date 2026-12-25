"""Green dot (read by me) and "Gelesen" (read by the other person) in the account manager's messages."""

import pytest

from scraper import managed_accounts as ma
from scraper.managed_accounts import AccountManager

UUID = "01a1e63f-a8a1-7390-aaea-96eebfadc988"


def inbox_payload(created_at: str) -> dict:
    return {"conversations": [{
        "id": UUID, "is_unread_by_current_user": True, "opposite_users": [{"data": {"id": "7", "login_name": "anna"}}],
        "last_message": {"created_at": created_at, "data": {"content": "Hallo"}, "message_type": "message"},
    }]}


class FakeAcc:
    domain = "vinted.de"

    def status(self):
        return {"user_id": 1}


class FakeManager(AccountManager):
    def __init__(self, inbox, read_by_other=True, is_seen=None, old_404=False, extra=()):
        super().__init__(session=None)
        self.inbox_data = inbox
        self.read_by_other = read_by_other
        self.is_seen = is_seen
        self.old_404 = old_404
        self.extra = list(extra)

    async def _account(self, account_id):
        return FakeAcc()

    async def _call(self, account_id, method, path, **kw):
        if path.startswith("/messaging/main/inbox"):
            return self.inbox_data
        if path.startswith("/messaging/main/conversations/"):
            conv = {"id": UUID, "core_id_deprecated": 555, "messages": [
                {"id": "m1", "sender_id": "1", "created_at": "2026-11-17T10:00:00Z",
                 "data": {"entity_type": "message", "entity": {"body": "Noch da?"}}}] + self.extra}
            if self.is_seen is not None:
                conv["is_seen"] = self.is_seen
            return conv
        if path == "/conversations/555":
            if self.old_404:
                raise ma.ManagedAccountError("Artikel kann nicht mehr gefunden werden", 404)
            return {"conversation": {"read_by_opposite_user": self.read_by_other, "transaction": {}}}
        raise AssertionError(path)


@pytest.fixture(autouse=True)
def read_file(tmp_path, monkeypatch):
    monkeypatch.setattr(ma, "READ_FILE", str(tmp_path / "read.json"))


async def test_dot_disappears_after_opening_and_survives_restart():
    mgr = FakeManager(inbox_payload("2020-01-01T10:00:00+01:00"))
    assert (await mgr.inbox(1))["conversations"][0]["unread"] is True
    await mgr.conversation(1, UUID)
    assert (await mgr.inbox(1))["conversations"][0]["unread"] is False
    fresh = FakeManager(inbox_payload("2020-01-01T10:00:00+01:00"))      # new process reads the file
    assert (await fresh.inbox(1))["conversations"][0]["unread"] is False


async def test_newer_message_makes_chat_unread_again():
    mgr = FakeManager(inbox_payload("2020-01-01T10:00:00Z"))
    await mgr.conversation(1, UUID)
    mgr.inbox_data = inbox_payload("2099-01-01T10:00:00Z")
    assert (await mgr.inbox(1))["conversations"][0]["unread"] is True


async def test_other_account_is_not_affected():
    mgr = FakeManager(inbox_payload("2020-01-01T10:00:00Z"))
    await mgr.conversation(1, UUID)
    assert (await mgr.inbox(2))["conversations"][0]["unread"] is True


@pytest.mark.parametrize("flag", [True, False])
async def test_read_by_other_comes_from_old_layout(flag):
    detail = await FakeManager(inbox_payload("2020-01-01T10:00:00Z"), read_by_other=flag).conversation(1, UUID)
    assert detail["read_by_other"] is flag


@pytest.mark.parametrize("flag", [True, False])
async def test_read_by_other_from_new_layout_when_old_is_gone(flag):
    """18.12.2026: old /conversations/<n> answers 404 for every chat -> is_seen of the new layout."""
    detail = await FakeManager(inbox_payload("2020-01-01T10:00:00Z"), is_seen=flag, old_404=True).conversation(1, UUID)
    assert detail["read_by_other"] is flag


async def test_answer_from_other_means_read():
    answer = {"id": "m2", "sender_id": "7", "created_at": "2026-11-17T11:00:00Z",
              "data": {"entity_type": "message", "entity": {"body": "Ja"}}}
    detail = await FakeManager(inbox_payload("2020-01-01T10:00:00Z"), is_seen=False, old_404=True,
                               extra=[answer]).conversation(1, UUID)
    assert detail["read_by_other"] is True


def test_epoch_parses_vinted_times():
    assert ma._epoch("1970-01-01T00:01:00Z") == 60
    assert ma._epoch("1970-01-01T01:01:00+01:00") == 60
    assert ma._epoch(60) == 60 and ma._epoch("kaputt") is None and ma._epoch(None) is None


async def test_check_can_read_chat_without_clearing_the_dot():
    mgr = FakeManager(inbox_payload("2020-01-01T10:00:00Z"))
    await mgr.conversation(1, UUID, mark_read=False)
    assert (await mgr.inbox(1))["conversations"][0]["unread"] is True
