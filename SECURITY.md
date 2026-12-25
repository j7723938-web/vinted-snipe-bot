# Sicherheit

## Lücke melden

Bitte **keine** öffentlichen Issues für Sicherheitslücken. Nutze stattdessen
GitHubs privates Meldeformular: **Security → Report a vulnerability** in diesem
Repository. Du bekommst so schnell wie möglich eine Antwort.

## Hinweise für den Betrieb

- `.env` niemals committen – sie enthält `JWT_SECRET`, `CONFIG_ENCRYPTION_KEY`
  und ggf. den Discord-Token. Die `.gitignore` schließt sie bereits aus.
- `JWT_SECRET` und `CONFIG_ENCRYPTION_KEY` vor dem ersten Start ändern.
  Discord-Token und verknüpfte Vinted-Sitzungen werden mit
  `CONFIG_ENCRYPTION_KEY` (Fernet) verschlüsselt in der Datenbank gespeichert.
- Das Dashboard nicht ungeschützt ins Internet stellen. Davor gehört ein
  HTTPS-Reverse-Proxy (Caddy, Traefik, nginx + Let's Encrypt); dann
  `COOKIE_SECURE=true` setzen.
- Die Anmeldung hat eine eingebaute Sperre gegen Passwort-Raten
  (`backend/auth/login_guard.py`).
- Beim Teilen von Logs Tokens und Cookies entfernen.
