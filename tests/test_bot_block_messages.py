"""Wartung 20.12.2026: Bei Vinteds Bot-Schutz-Sperre (DataDome, HTTP 403) darf nicht „Token neu kopieren“
gemeldet werden, und die Inbox darf nicht auf die tote alte Adresse ausweichen (verdeckte den Grund mit 404)."""
import asyncio

import pytest

from scraper.account import AccountState, VintedAccount, VintedApiError, VintedAuthError, looks_like_bot_block


class _Headers(dict):
    def getall(self, name, default=None):
        return default or []


class _Resp:
    def __init__(self, status, body, headers=None):
        self.status = status
        self._body = body
        self.headers = _Headers(headers or {})

    async def text(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    def __init__(self, resp):
        self.resp = resp

    def post(self, *a, **kw):
        return self.resp


def _account(resp):
    acc = VintedAccount(_Session(resp))
    acc._loaded = True
    acc._state = AccountState(domain="vinted.de", access_token="", refresh_token="x" * 40)
    return acc


def test_markers():
    assert looks_like_bot_block('{"url":"https://geo.captcha-delivery.com/captcha/?initialCid=1"}')
    assert looks_like_bot_block("<!DOCTYPE html><html><body>blocked</body></html>")
    assert looks_like_bot_block("", _Headers({"cf-mitigated": "challenge"}))
    assert not looks_like_bot_block('{"code": 106, "message": "invalid_grant"}')
    assert not looks_like_bot_block("")


def test_refresh_blocked_is_not_auth_error():
    acc = _account(_Resp(403, '{"url":"https://geo.captcha-delivery.com/captcha/"}'))
    with pytest.raises(VintedApiError) as info:
        asyncio.run(acc.refresh(force=True))
    assert info.value.status == 403
    assert "Bot-Schutz" in str(info.value) and "kopieren" not in str(info.value)
    assert acc._state.last_error is None          # Dashboard zeigt nicht „Token neu eintragen“


def test_refresh_rejected_token_still_auth_error():
    acc = _account(_Resp(401, '{"code": 106, "message": "invalid"}'))
    with pytest.raises(VintedAuthError):
        asyncio.run(acc.refresh(force=True))
    acc = _account(_Resp(403, '{"code": 106, "message": "invalid"}'))
    with pytest.raises(VintedAuthError):
        asyncio.run(acc.refresh(force=True))


def test_inbox_no_fallback_when_blocked():
    from scraper.managed_accounts import AccountManager, ManagedAccountError

    calls = []

    async def fake_call(self, account_id, method, path, **kw):
        calls.append(path)
        raise ManagedAccountError("Vinteds Bot-Schutz (Captcha) blockiert", 403)

    mgr = AccountManager.__new__(AccountManager)
    mgr._call = fake_call.__get__(mgr)
    with pytest.raises(ManagedAccountError) as info:
        asyncio.run(mgr.inbox(1))
    assert info.value.status == 403
    assert calls == ["/messaging/main/inbox"]


def test_inbox_falls_back_on_other_errors():
    from scraper.managed_accounts import AccountManager, ManagedAccountError

    calls = []

    async def fake_call(self, account_id, method, path, **kw):
        calls.append(path)
        if "messaging" in path:
            raise ManagedAccountError("weg", 404)
        return {"conversations": []}

    mgr = AccountManager.__new__(AccountManager)
    mgr._call = fake_call.__get__(mgr)
    asyncio.run(mgr.inbox(1))
    assert len(calls) == 2
