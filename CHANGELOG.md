# Changelog

Alle nennenswerten Änderungen an diesem Projekt. Format angelehnt an
[Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionen nach
[Semantic Versioning](https://semver.org/lang/de/).

## [1.0.0] – 2026-12-25

Erste öffentliche Version.

### Enthalten
- Scraper mit beliebig vielen Filtern (Vinted-Such-Link), frischer Suche,
  Verkäufer-Radar, Sprach-Fächer, Erkennung veralteter Artikel, Sperr-Ruhe bei
  HTTP 403 und Ampel gegen Drosselung.
- Discord-Bot mit Treffer-Embeds, schnellem Versand über Webhooks und den
  Knöpfen Autobuy, Angebot, Favorit, Verfügbarkeit prüfen und Verkäufer sperren.
- Community-Modus: eigene Filter je Mitglied, private Treffer-Kanäle, eigene
  Vinted-Konten (`/setup`, `/konto`), `/relist`, `/gewinn`, `/einstellungen`,
  `/help`, Tutorial-Kanal und `/admin`.
- React-Dashboard: Filter, Favoriten, Live-Logs, Einstellungen, Backup.
- Docker Compose (x86_64 + ARM64), GitHub-Actions-CI, 205 Tests.
