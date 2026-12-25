"""Einfacher Artikel-Helfer (vervollständigter Entwurf, 22.11.).

Bewusst OHNE cloudscraper: das Paket umgeht Vinteds Bot-Schutz - das ist im Projekt nicht erlaubt.
Benutzt dieselben Kopfzeilen und dieselbe Auswertung wie der Bot (scraper/vinted_client.py).

Synchron (requests) - für Skripte/Tests gedacht. Im Bot selbst die async-Versionen benutzen:
``VintedClient.item_status`` / ``item_details`` und ``BuyerService.prepare_checkout`` (🚀-Knopf).
"""

from __future__ import annotations

import requests

from scraper.vinted_client import HTML_HEADERS, extract_item_details, extract_item_status


class PurchaseNotPossible(RuntimeError):
    """Etwas, das der Bot absichtlich nicht selbst macht (Grund steht in der Meldung)."""


class VintedScraper:
    def __init__(self, session: requests.Session | None = None, timeout: float = 10.0):
        self.scraper = session or requests.Session()
        self.scraper.headers.update(HTML_HEADERS)
        self.timeout = timeout

    def get_article(self, article_url: str) -> str | None:
        """HTML der Artikelseite, oder None (gelöscht/nicht erreichbar).
        403/429 = Vinted bremst gerade -> Fehler, damit man nicht weiter anfragt."""
        response = self.scraper.get(article_url, timeout=self.timeout)
        if response.status_code in (403, 429):
            raise RuntimeError(f"Vinted blockt gerade (HTTP {response.status_code}) - bitte später nochmal")
        if response.status_code == 200:
            return response.text
        return None

    def article_info(self, article_url: str) -> dict | None:
        """Ausgewertete Seite: status (active/reserved/sold/deleted/unknown), Preis, Favoriten,
        Beschreibung, Upload-Alter ... - oder None, wenn es den Artikel nicht gibt."""
        html = self.get_article(article_url)
        if html is None:
            return None
        return {**extract_item_details(html), **extract_item_status(html)}

    def reserve_article(self, article_url: str) -> None:
        """Gibt es bei Vinted für Käufer nicht. Eine Kauf-Anfrage reserviert NICHTS
        (wer zuerst bezahlt, kauft) - darum ehrlich ein Fehler statt einer Schein-Reservierung."""
        raise PurchaseNotPossible(
            "Vinted kennt keine Reservierung durch Käufer. Nur der Verkäufer kann einen Artikel "
            "reservieren. Schnell kaufen: 🚀-Autobuy-Knopf unter dem Treffer.")

    def is_article_reserved(self, article_url: str) -> bool:
        """True, wenn der Verkäufer den Artikel reserviert hat (laut Artikelseite)."""
        info = self.article_info(article_url)
        return bool(info) and info.get("status") == "reserved"

    def is_article_available(self, article_url: str) -> bool:
        """True, wenn man ihn gerade kaufen kann (nicht verkauft/gelöscht/reserviert)."""
        info = self.article_info(article_url)
        return bool(info) and info.get("status") == "active"

    def confirm_purchase(self, article_url: str) -> None:
        """Bezahlen bestätigt IMMER der Nutzer selbst auf Vinted (Projektregel: kein Kauf ohne
        Bestätigung). Die Kasse ist vom Server aus außerdem durch DataDome gesperrt."""
        raise PurchaseNotPossible(
            "Bezahlen geht nur selbst: 🚀-Knopf -> 'Zum Kauf (Chat öffnen)' -> 'Kaufen' auf Vinted.")
