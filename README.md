<div align="center">

# 🛍️ Vinted Snipe-Bot

**Neue Vinted-Inserate in Sekunden auf Discord – selbst gehostet, mit Web-Dashboard.**

[![CI](https://github.com/j7723938-web/vinted-snipe-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/j7723938-web/vinted-snipe-bot/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![Python 3.12](https://img.shields.io/badge/Python-3.12-blue?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white)
![discord.py](https://img.shields.io/badge/discord.py-2.x-5865F2?logo=discord&logoColor=white)
![React](https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=black)
![Docker](https://img.shields.io/badge/Docker-x86__64%20%7C%20ARM64-2496ED?logo=docker&logoColor=white)

</div>

---

Der Bot überwacht beliebig viele Vinted-Suchen und schickt jeden neuen Treffer
als übersichtliche Discord-Nachricht, mit Bildern, Preis inklusive Gebühren und
Knöpfen zum direkten Handeln. Läuft komplett auf deinem eigenen Server oder
Raspberry Pi mit Docker Compose.

> [!WARNING]
> Inoffizielles Hobby-Projekt, **nicht** mit Vinted verbunden. Automatisierte
> Zugriffe können gegen die Nutzungsbedingungen von Vinted verstoßen.
> Nutzung auf eigenes Risiko. Der Bot umgeht **keinen** Bot-Schutz (keine
> Proxys, keine Captcha-Dienste) und **kauft nie ohne deine Bestätigung**.

## Inhalt

- [Funktionen](#-funktionen)
- [Schnellstart](#-schnellstart)
- [Discord einrichten](#-discord-einrichten)
- [Discord-Befehle](#-discord-befehle)
- [Konfiguration](#%EF%B8%8F-konfiguration)
- [Architektur](#%EF%B8%8F-architektur)
- [Entwicklung & Tests](#-entwicklung--tests)
- [FAQ](#-faq)
- [Lizenz](#-lizenz)

## ✨ Funktionen

### Scraper
| | |
|---|---|
| 🔎 **Filter per Link** | Einfach eine Vinted-Suche einstellen (Marke, Größe, Preis, Zustand, Farbe, Land …) und den Link einfügen. Dazu Schlagwörter, Sperrwörter und Höchstpreis. |
| ⚡ **Frische Suche** | Vinted speichert jede Suchanfrage ca. 2 Minuten zwischen. Der Bot wechselt zwischen gleichwertigen Schreibweisen und bekommt so immer aktuelle Ergebnisse, **ohne mehr Anfragen**. |
| 📡 **Verkäufer-Radar** | Beobachtet die Kleiderschränke aktiver Verkäufer. Neue Artikel tauchen dort oft früher auf als in der Suche („⚡ Früh entdeckt“). |
| 🌍 **Sprach-Fächer** | Optional: wechselnde Sprach-Einstellung der Suche für noch schnellere Treffer. |
| 🕒 **Keine alten Artikel** | Der erste Durchlauf eines Filters ist „still“. Veraltete Inserate werden anhand der Artikel-Nummer erkannt. |
| 🛑 **Sperr-Ruhe** | Bei wiederholtem HTTP 403 pausiert der Bot **alle** Anfragen für einige Stunden, statt weiter anzufragen. |
| 🚦 **Drossel-Ampel** | Artikel- und Verkäuferseiten werden mit Abstand geladen. Bei HTTP 429 macht der Bot automatisch Pause. |

### Discord-Bot
| | |
|---|---|
| 🖼️ **Schöne Treffer** | Bilder-Galerie, Preis inkl. Gebühren, Marke, Größe, Zustand, Bewertungen und Live-Zeit („vor 12 Sekunden“). Die Beschreibung wird nachgereicht. |
| 🚀 **Schneller Versand** | Mehrere Webhooks je Kanal teilen sich die Arbeit: 5 Treffer in ~1 s statt ~5 s. |
| 🔘 **Knöpfe** | 🚀 **Autobuy** (öffnet die Kasse auf deinem Konto, bezahlen tust du selbst) · 💸 **Angebot** (x % günstiger) · ❤️ **Favorit** · 🔄 **Verfügbarkeit** · 🚫 **Verkäufer sperren** |
| 👥 **Community-Modus** | Jedes Mitglied kann eigene Filter anlegen, bekommt einen privaten Treffer-Kanal und kann eigene Vinted-Konten verknüpfen. |
| 🔁 **/relist** | Eigenen Artikel löschen und neu einstellen, mit leicht umformuliertem Text, damit er wieder oben steht. |
| 💰 **/gewinn** | Verkäufe minus Einkäufe für Monat, Vormonat und Jahr. |
| 🔔 **Meldungen** | Privatnachricht bei neuen Vinted-Nachrichten und Verkäufen. |
| 🛡️ **Admin-Schalter** | Funktionen für alle ein- und ausschalten. Fehler zeigen Mitgliedern eine freundliche Meldung („vorübergehend nicht verfügbar“). |

### Dashboard
Anmeldung mit Login-Schutz, Filterverwaltung, Favoriten, Live-Logs,
Discord- und allgemeine Einstellungen, Vinted-Konten mit Autobuy-Grenzen,
Backup-Export/-Import. Auch fürs Handy geeignet.

## 🚀 Schnellstart

**Voraussetzungen:** [Docker](https://docs.docker.com/get-docker/) mit dem Compose-Plugin und ein Discord-Bot ([Anleitung](docs/DISCORD_SETUP.md)).

```bash
git clone https://github.com/j7723938-web/vinted-snipe-bot.git
cd vinted-snipe-bot
cp .env.example .env
```

In `.env` mindestens diese zwei Werte setzen:

```bash
# JWT_SECRET
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
# CONFIG_ENCRYPTION_KEY
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Starten:

```bash
docker compose up -d --build
```

Ersten Admin anlegen (geht nur, solange es noch keinen Benutzer gibt):

```bash
curl -X POST http://localhost:8080/api/auth/register \
  -H "Content-Type: application/json" \
  -d '{"username": "admin", "password": "ein-langes-sicheres-passwort"}'
```

Dann `http://<server-ip>:8080` öffnen, anmelden, unter **Einstellungen →
Discord** den Bot-Token eintragen und unter **Filter** den ersten Filter anlegen.
Fertig. 🎉

Ausführlich: [docs/INSTALLATION.md](docs/INSTALLATION.md)

## 🤖 Discord einrichten

1. Im [Developer Portal](https://discord.com/developers/applications) eine Anwendung mit Bot anlegen und den Token kopieren.
2. Den Bot mit Scope `bot` + `applications.commands` einladen.
3. Bot-Rechte:

| Recht | Wofür |
|---|---|
| Kanäle ansehen, Nachrichten senden, Links einbetten, Nachrichtenverlauf lesen | Treffer posten |
| **Webhooks verwalten** | schneller Versand über mehrere Webhooks |
| **Kanäle verwalten** | private Treffer-Kanäle der Mitglieder |

Details: [docs/DISCORD_SETUP.md](docs/DISCORD_SETUP.md)

## 💬 Discord-Befehle

| Befehl | Beschreibung |
|---|---|
| `/help` | Hilfe mit einer Seite pro Thema |
| `/filter_neu` | Neuer Filter aus einem Vinted-Such-Link |
| `/filter_liste` | Eigene Filter anzeigen, anhalten, bearbeiten, löschen |
| `/setup` | Vinted-Konten verknüpfen (mehrere möglich), Abholstellen |
| `/konto` | Aktives Vinted-Konto wechseln |
| `/einstellungen` | Meldungen, privater Kanal, gesperrte Verkäufer |
| `/relist` | Eigenen Artikel neu einstellen |
| `/gewinn` | Gewinn-Übersicht |
| `/verkaeufer_sperren` | Verkäufer ausblenden |
| `/admin …` | Nur Administratoren: Tutorial, Funktionen an/aus, Status |

## ⚙️ Konfiguration

Alle Werte stehen in [`.env.example`](.env.example). Die wichtigsten:

| Variable | Standard | Bedeutung |
|---|---|---|
| `JWT_SECRET` | – | **Pflicht.** Schlüssel für Anmelde-Tokens |
| `CONFIG_ENCRYPTION_KEY` | – | **Pflicht.** Verschlüsselt Discord-Token und Vinted-Sitzungen in der DB |
| `DISCORD_BOT_TOKEN` | – | Bot-Token (auch im Dashboard setzbar) |
| `DISCORD_DEFAULT_CHANNEL_ID` | – | Kanal für Filter ohne eigenen Kanal |
| `POLL_INTERVAL_SECONDS` | `30` | Abstand zwischen zwei Abfragen desselben Filters |
| `MAX_CONCURRENT_SEARCHES` | `4` | Gleichzeitige Suchen |
| `COOKIE_SECURE` | `false` | `true` hinter einem HTTPS-Reverse-Proxy |
| `DATABASE_URL` | SQLite | Optional Postgres (`postgresql+asyncpg://…`) |

Weitere Feineinstellungen (Radar, frische Suche, Webhooks pro Kanal, Höchstzahl
der Filter je Mitglied …) werden zur Laufzeit in der Datenbank gespeichert.

## 🏗️ Architektur

Ein einziger Python-Prozess mit **einer** asyncio-Event-Loop. Sparsam genug für
einen Raspberry Pi.

```mermaid
flowchart LR
    V[(Vinted)] <-- aiohttp --> S[Scraper<br/>Poller · Radar · Ampel]
    S --> DB[(SQLite / Postgres)]
    S --> N[Notifier<br/>Webhook-Pool]
    N --> D[Discord]
    D -- Knöpfe & Befehle --> B[Discord-Bot]
    B --> S
    UI[React-Dashboard] -- REST / WebSocket --> API[FastAPI]
    API --> DB
    API --- S
    subgraph Docker
      S
      N
      B
      API
      DB
    end
```

```
backend/    FastAPI: API + Start von Bot und Poller
bot/        Discord-Bot: Befehle, Menüs, Knöpfe, Versand
scraper/    Vinted-Client, Poller, Radar, Autobuy, Konten
filters/    Filter-Schemas, URL-Auswertung, Matcher
database/   SQLAlchemy-Modelle
config/     Einstellungen aus .env + Laufzeit-Einstellungen
frontend/   React-Dashboard (Vite, Tailwind)
docker/     Dockerfiles + nginx
tests/      pytest (205 Tests)
docs/       Installation, Discord, Autobuy, Scraping-Hinweise
```

## 🧪 Entwicklung & Tests

```bash
pip install -r requirements-dev.txt
pytest -q

cd frontend && npm install && npm run build
```

Jeder Push wird von [GitHub Actions](.github/workflows/ci.yml) geprüft.
Wie du beitragen kannst, steht in [CONTRIBUTING.md](CONTRIBUTING.md).

## ❓ FAQ

<details>
<summary><b>Kauft der Bot automatisch?</b></summary>

Nein. 🚀 Autobuy legt auf deinem Konto die Kauf-Anfrage an und öffnet die
Kasse. Bezahlen musst du immer selbst (3D-Secure). Siehe [docs/AUTOBUY.md](docs/AUTOBUY.md).
</details>

<details>
<summary><b>Warum kommen Treffer manchmal mit Verzögerung?</b></summary>

Vinted schaltet neue Artikel in der Suche verzögert frei. Frische Suche und
Verkäufer-Radar verkürzen das deutlich. Details: [docs/SCRAPING_NOTES.md](docs/SCRAPING_NOTES.md).
</details>

<details>
<summary><b>Was passiert bei einer Sperre (HTTP 403)?</b></summary>

Die „Sperr-Ruhe“ stoppt alle Anfragen an Vinted für 4 Stunden, danach folgt
eine einzige Test-Anfrage. Ist die Sperre noch da, verlängert sich die Pause
(8 / 16 / 24 Stunden). Im Dashboard siehst du den Status und kannst sofort
testen.
</details>

<details>
<summary><b>Wo liegen meine Daten?</b></summary>

Lokal im Docker-Volume `vinted_data`. Tokens und Vinted-Sitzungen werden
verschlüsselt gespeichert. Nichts geht an fremde Dienste außer Vinted und Discord.
</details>

## 🔒 Sicherheit

Siehe [SECURITY.md](SECURITY.md). Sicherheitslücken bitte privat melden.

## 📄 Lizenz

[MIT](LICENSE). Nutzung auf eigenes Risiko, ohne Gewähr.
