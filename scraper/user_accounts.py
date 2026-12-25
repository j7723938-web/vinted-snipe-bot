"""
Lets the Account-Manager read functions (inbox, orders ...) work on a Vinted
account that a Discord user linked with /setup (scraper.account.AccountRegistry),
without copying their parsing code. Only reading is used from here
(Discord /gewinn + Meldungen).
"""

from __future__ import annotations

from typing import Any

from scraper.account import VintedAccount, VintedAuthError
from scraper.managed_accounts import AccountManager


class LinkedAccountView(AccountManager):
    """AccountManager that always talks to one given VintedAccount (account_id is ignored)."""

    def __init__(self, base: AccountManager, account: VintedAccount) -> None:
        super().__init__(base._session, base._csrf)
        self._one = account

    async def _account(self, account_id: int) -> VintedAccount:
        return self._one

    async def _linked(self, account_id: int) -> VintedAccount:
        if not self._one.is_linked:
            raise VintedAuthError("Vinted-Konto ist nicht (mehr) angemeldet - nutze /setup erneut.")
        return self._one

    def _seen_by_me(self, account_id: int, conversation_id: str, updated: Any) -> bool:
        return False            # the dashboard "read" marker belongs to the managed accounts only

    def _mark_read(self, account_id: int, conversation_id: str) -> None:
        return None             # Konto-Portal/Discord: nichts in die Gelesen-Datei des Dashboards schreiben


def view_for(base: AccountManager, account: VintedAccount) -> LinkedAccountView:
    return LinkedAccountView(base, account)
