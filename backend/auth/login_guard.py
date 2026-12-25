"""
Sperre gegen Passwort-Raten beim Dashboard-Login (Sicherheitsprüfung 07.12.2026).

Zusätzlich zum Limit 5/min je IP (slowapi):
- je IP: 8 Fehlversuche in 1 h -> diese IP 1 h gesperrt (jede weitere Sperre doppelt so lang, max. 24 h)
- je Benutzername (gegen viele IPs): 30 Fehlversuche in 1 h -> nur noch 1 Versuch je 20 s für diesen Namen
Erfolgreiche Anmeldung setzt die Zähler der IP zurück. Nur im Speicher (Neustart = frisch).
"""

from __future__ import annotations

import logging
import time

logger = logging.getLogger("backend.login_guard")

WINDOW = 3600.0
IP_MAX_FAILS = 8
IP_BAN_SECONDS = 3600.0
IP_BAN_MAX = 24 * 3600.0
USER_MAX_FAILS = 30
USER_SLOW_SECONDS = 20.0
MAX_ENTRIES = 20000


class LoginGuard:
    def __init__(self) -> None:
        self.ip_fails: dict[str, list[float]] = {}
        self.ip_ban: dict[str, tuple[float, float]] = {}      # ip -> (until, last ban length)
        self.user_fails: dict[str, list[float]] = {}
        self.user_last_try: dict[str, float] = {}

    def _trim(self, d: dict[str, list[float]], key: str, now: float) -> list[float]:
        lst = [t for t in d.get(key, []) if now - t < WINDOW]
        if lst:
            d[key] = lst
        else:
            d.pop(key, None)
        return lst

    def check(self, ip: str, username: str, now: float | None = None) -> str | None:
        """None = darf versuchen, sonst Text für die Fehlermeldung."""
        now = now or time.time()
        until, _ = self.ip_ban.get(ip, (0.0, 0.0))
        if until > now:
            return f"Zu viele falsche Versuche – gesperrt für {int((until - now) // 60) + 1} min"
        name = username.strip().lower()
        if len(self._trim(self.user_fails, name, now)) >= USER_MAX_FAILS:
            if now - self.user_last_try.get(name, 0.0) < USER_SLOW_SECONDS:
                return "Zu viele falsche Versuche für diesen Namen – bitte kurz warten"
            self.user_last_try[name] = now
        return None

    def failed(self, ip: str, username: str, now: float | None = None) -> None:
        now = now or time.time()
        if len(self.ip_fails) > MAX_ENTRIES:
            self.ip_fails.clear()
            self.user_fails.clear()
        name = username.strip().lower()
        self.ip_fails.setdefault(ip, []).append(now)
        self.user_fails.setdefault(name, []).append(now)
        fails = self._trim(self.ip_fails, ip, now)
        logger.warning("Dashboard-Login fehlgeschlagen: IP %s, Name „%s“ (%d in 1 h)", ip, name[:40], len(fails))
        if len(fails) >= IP_MAX_FAILS:
            _, last = self.ip_ban.get(ip, (0.0, 0.0))
            length = min(IP_BAN_MAX, last * 2 if last else IP_BAN_SECONDS)
            self.ip_ban[ip] = (now + length, length)
            self.ip_fails.pop(ip, None)
            logger.warning("Dashboard-Login: IP %s für %d min gesperrt", ip, length // 60)

    def success(self, ip: str) -> None:
        self.ip_fails.pop(ip, None)


guard = LoginGuard()
