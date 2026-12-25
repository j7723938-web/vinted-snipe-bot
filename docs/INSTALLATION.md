# Installation

## Voraussetzungen

- Docker + Docker Compose Plugin (`docker compose version` sollte funktionieren)
- Ein Discord-Bot-Token (siehe `DISCORD_SETUP.md`)
- Läuft auf x86_64 und ARM64 (z. B. Raspberry Pi 4/5 mit 64-bit-OS)

## 1. Projekt holen

```bash
git clone <repo-url> vinted-snipe-bot
cd vinted-snipe-bot
```

## 2. Konfigurieren

```bash
cp .env.example .env
```

Dann `.env` bearbeiten und mindestens setzen:

- `JWT_SECRET` - erzeugen mit:
  `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`
- `CONFIG_ENCRYPTION_KEY` - erzeugen mit:
  `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
- `DISCORD_BOT_TOKEN`, `DISCORD_GUILD_ID`, `DISCORD_DEFAULT_CHANNEL_ID` (siehe `DISCORD_SETUP.md`)
- `CORS_ORIGINS` - im Standard-Setup (Nginx liefert Frontend + API unter
  demselben Origin auf Port 8080) meist irrelevant, da der Browser nie eine
  echte Cross-Origin-Anfrage macht. Nur anpassen, wenn du die API direkt von
  einer anderen Domain/App aus ansprechen willst - dann die Origin dieser
  anderen Quelle eintragen (nicht die IP des Pi selbst).

## 3. Starten

```bash
docker compose up -d --build
```

Das Dashboard ist danach unter `http://<pi-ip>:8080` erreichbar.

## 4. Ersten Benutzer anlegen

Solange noch kein Benutzer existiert, ist die Registrierung offen:

```bash
curl -X POST http://<pi-ip>:8080/api/auth/register \
  -H "Content-Type: application/json" \
  -d '{"username": "admin", "password": "ein-sicheres-passwort"}'
```

Danach im Browser unter `http://<pi-ip>:8080` einloggen. Jeder weitere
Benutzer muss über die Einstellungen-Seite von einem Admin angelegt werden.

## 5. Ersten Filter anlegen

Im Dashboard unter **Filter → Neuer Filter**. Der erste Poll-Durchlauf eines
neuen Filters ist bewusst ein "stiller" Baseline-Lauf (siehe
`scraper/poller.py`) - es werden also keine alten Bestandsinserate
nachträglich in Discord gepostet, sondern erst ab dem zweiten Durchlauf.

## Updates einspielen

```bash
git pull
docker compose up -d --build
```

Die SQLite-Datenbank liegt in einem benannten Docker-Volume (`vinted_data`)
und bleibt bei Rebuilds erhalten.

## Logs ansehen

```bash
docker compose logs -f backend
```

Live-Logs sind zusätzlich im Dashboard unter **Logs** sichtbar.
