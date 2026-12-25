from scraper.account_watch import diff_messages, diff_sold, normalize_settings


def test_first_run_reports_nothing():
    new, seen = diff_messages(None, [{"id": "a", "unread": True, "updated": "1"}])
    assert new == [] and seen == {"a": "1"}
    new, known = diff_sold(None, [{"transaction_id": 5}])
    assert new == [] and known == ["5"]


def test_new_unread_message_once():
    seen = {"a": "1"}
    convs = [{"id": "a", "unread": True, "updated": "2"}, {"id": "b", "unread": False, "updated": "3"}]
    new, seen = diff_messages(seen, convs)
    assert [c["id"] for c in new] == ["a"]
    new, seen = diff_messages(seen, convs)          # same state again -> no repeat
    assert new == []


def test_new_chat_unread():
    new, _ = diff_messages({}, [{"id": "x", "unread": True, "updated": "9"}])
    assert len(new) == 1


def test_new_sale():
    new, known = diff_sold(["1"], [{"transaction_id": 2}, {"transaction_id": 1}])
    assert [o["transaction_id"] for o in new] == [2]
    new, _ = diff_sold(known, [{"transaction_id": 2}])
    assert new == []


def test_settings_clamped():
    s = normalize_settings({"interval": 5, "discord_user_id": "abc", "sold": False})
    assert s["interval"] == 60 and s["discord_user_id"] == "" and s["sold"] is False and s["messages"] is True


def test_community_user_gets_own_dm(monkeypatch):
    import asyncio

    import bot.community as cm
    import scraper.account_watch as aw
    import scraper.user_accounts as ua

    class FakeAcc:
        def status(self):
            return {"login": "anna", "user_id": 42, "domain": "vinted.de"}

    class FakeRegistry:
        async def get(self, uid):
            return FakeAcc() if uid == "7" else None

    calls = {"n": 0}

    class FakeView:
        async def inbox(self, aid):
            calls["n"] += 1
            stamp = str(calls["n"])
            return {"conversations": [{"id": "c1", "unread": True, "updated": stamp, "last_message": "Hi"}]}

        async def orders(self, aid, kind):
            return {"orders": []}

    class FakeMgr:
        async def list(self):
            return []

    async def users():
        return [("7", {"messages": True, "sold": False, "paused_filters": []}),
                ("8", {"messages": True, "sold": False, "paused_filters": []})]

    async def no_sleep(_s):
        return None

    monkeypatch.setattr(cm, "users_with_notifications", users)
    monkeypatch.setattr(ua, "view_for", lambda base, acc: FakeView())
    monkeypatch.setattr(aw.asyncio, "sleep", no_sleep)
    w = aw.AccountWatcher(FakeMgr(), notifier=None)
    w.registry = FakeRegistry()
    w._state = {}
    w._save_state = lambda: None
    sent = []

    async def fake_send(ev, cfg):
        sent.append(ev)

    w.send = fake_send
    cfg = normalize_settings({"enabled": False})
    asyncio.run(w.check_once(cfg))          # first run: only remember
    assert sent == []
    asyncio.run(w.check_once(cfg))          # changed unread chat -> one DM to user 7 only
    assert len(sent) == 1 and sent[0].target_user == "7" and sent[0].account_label == "anna"
