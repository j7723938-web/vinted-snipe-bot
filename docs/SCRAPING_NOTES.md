# Scraping-Hinweise & Design-Entscheidungen

Dieses Dokument erklärt bewusst getroffene Entscheidungen, die vom
ursprünglichen Lastenheft abweichen - damit sie beim Weiterentwickeln nicht
versehentlich "repariert" werden.

## Autobuy

Wurde am 08.11.2026 auf Wunsch eingebaut, **mit manueller
Zahlungsbestätigung**. Siehe [AUTOBUY.md](AUTOBUY.md). Die ursprünglichen
Bedenken (Vinted-AGB, finanzielles Risiko) gelten weiter. Deshalb gibt es
Freigabeliste, Preisgrenze, Tageslimit, und das Bezahlen bleibt immer beim
Menschen.

Der "⭐ Merken"-Button speichert ein Inserat nur in der **eigenen**
Datenbank (Tabelle `favorite_listings`) und greift nicht auf Vinted zu.

## Wie der Scraper funktioniert

Vinted bietet keine öffentliche Such-/Katalog-API für Drittanbieter. Dieses
Projekt spricht dieselben internen Endpunkte an, die auch die Web-Oberfläche
von Vinted nutzt. Stand 11/2026 ist das `GET https://api.vinted.<tld>/svc-catalogue/items`
(Header `Locale` + `X-Anon-Id`, Filter als `attribute_ids[brand]=53,14`,
`attribute_ids[catalog]=…`, `attribute_ids[size]=…`). Aus einem eingefügten
Vinted-Link werden `brand_ids[]`, `size_ids[]`, `catalog[]` … automatisch
umgerechnet (`scraper/vinted_client.py: catalog_params_from_url`). Fallback ist
die HTML-Seite `/catalog` (Block `"items":{"items":[{"productItem":…}]}`).
Das alte `/api/v2/catalog/items` liefert 403/404. Das bedeutet konkret:

1. **Nicht offiziell, kann sich jederzeit ändern.** Feldnamen in
   `scraper/parser.py` sind defensiv mit mehreren Fallback-Schlüsseln
   implementiert - wenn Vinted das Antwortformat ändert, ist das die erste
   Stelle zum Nachschauen.
2. **Vinted betreibt Bot-Erkennung (Datadome).** Unter anhaltender/hoher
   Anfragefrequenz liefert der JSON-Endpunkt zunehmend HTTP 403. Der Client
   fällt dann automatisch auf das Lesen der öffentlichen Such-HTML-Seite
   zurück (`scraper/vinted_client.py::_search_html_fallback`) - das ist
   weiterhin nur das Lesen einer öffentlichen Seite, kein Bypass.
3. **Bewusst keine Umgehungstechnik.** Dieses Projekt implementiert **kein**
   TLS-Fingerprint-Spoofing (z. B. curl-cffi mit Chrome-Impersonation), keine
   Residential-Proxy-Rotation und kein CAPTCHA-Solving. Das ist der übliche
   Weg, mit dem "Vinted-Scraper-Projekte" versuchen, Datadome dauerhaft zu
   umgehen - das ist hier bewusst ausgeklammert. Wenn beide Fallbacks
   blockiert werden, ist das ein Signal, das Poll-Intervall zu erhöhen, nicht
   ein Bug, den man wegoptimieren sollte.
4. **Filterung nach Marke/Kategorie/Größe/Farbe/Material/Zustand läuft
   clientseitig**, nicht über Vintes interne numerische Katalog-IDs. Diese
   IDs sind undokumentiert, ändern sich und wären als statische Tabelle
   brüchig. Stattdessen holt der Client ein breiteres Ergebnis (nur nach
   Text/Preis serverseitig vorgefiltert) und `filters.FilterMatcher` wendet
   alle Filterdimensionen clientseitig auf die lesbaren Felder an
   (`brand_title`, `size_title`, `status`, ...). Das ist robuster gegenüber
   Änderungen an Vinteds ID-Schema als eine hartkodierte Tabelle.

## Rechtlicher Hinweis (keine Rechtsberatung)

Vinteds Nutzungsbedingungen untersagen ausdrücklich den Einsatz von Bots,
Scraping- und Crawling-Software. Ein Verstoß führt in der Praxis in aller
Regel zu einer Kontosperrung, nicht zu rechtlichen Schritten gegen
Einzelpersonen - das ist trotzdem ein bewusstes Risiko, das du eingehst,
wenn du dieses Projekt betreibst. Nutze es für den persönlichen Gebrauch mit
vernünftigen Poll-Intervallen, nicht für gewerbliches Scraping in großem
Maßstab.

## Bekannte Grenzen (ehrlich benannt)

- Verkäuferbewertung/Anzahl Bewertungen sind nur so vollständig, wie das
  Katalog-Suchergebnis sie liefert - je nach Vinted-Version kann das `null`
  sein. Für vollständige Werte bräuchte man einen zusätzlichen Request pro
  Verkäufer:in (`/api/v2/users/{id}`), was hier bewusst nicht standardmäßig
  aktiviert ist (mehr Requests = höheres Blockierungsrisiko).
- Die Länder-zu-Domain-Zuordnung in `scraper/vinted_client.py` ist
  best-effort - vor Verlass auf ein selten genutztes Land prüfen.
- `max_concurrent_searches` ist aktuell nur beim Start konfigurierbar
  (sitzt in einem `asyncio.Semaphore`, der einmal beim Hochfahren erzeugt
  wird) - Änderung erfordert einen Neustart des Backend-Containers.

## Update: JSON-Route abgeschaltet, HTML-Katalogseite

`/api/v2/catalog/items` antwortet fuer Nicht-App-Clients inzwischen mit HTTP 404.
Der Client merkt sich das pro Domain fuer eine Stunde und liest stattdessen die
oeffentliche Seite `/catalog`; die Inserate stecken dort im Next.js-Payload
(`self.__next_f.push`). Das Format ist inoffiziell und kann sich aendern.
Diagnose: `docker compose exec backend python -m scraper.debug_fetch`.

## Frische Suche (23.11.2026, `scraper/fresh_search.py`)

Live gemessen (Messskripte nur in /tmp):

- Vinteds Suche merkt sich das Ergebnis **jeder einzelnen Suchanfrage** ~120 s (117–126 s).
  Der "2-Minuten-Takt" gilt je Anfrage: vier verschiedene Suchen in derselben Sprache hatten
  vier verschiedene Zeitpunkte. Sitzung (anon_id) und Domain spielen keine Rolle.
- Gespeichert wird unter einer bereinigten Form: Parameter-Reihenfolge, `per_page`, `time`,
  `30` = `30.0` = `30.00`, leeres `search_text` → derselbe Speicherplatz.
- Anderer Zahlenwert (`price_from=0.37`) oder andere Reihenfolge der Marken-IDs (`4273,88`
  statt `88,4273`) → neuer Speicherplatz, der **sofort frisch** berechnet wird
  (Test: neuer Artikel 54 s früher als in der normalen Schreibweise).
- Darum fragt jeder Filter jede Runde mit einem anderen, wirkungslosen `price_from`
  (0,01–0,99 €; hat der Filter einen Mindestpreis P, dann P−0,01 … P−0,99 und Artikel unter
  P werden aussortiert). Ein Wert wird erst nach > 130 s wieder benutzt. Gleich viele Anfragen.
- Cache-Fehltreffer kosten ~170 ms statt ~80 ms Antwortzeit.
- Ist die Frische Suche an, ist der Sprach-Fächer aus (die eigene Sprache ist dann schon aktuell).
  Einstellung `search_fresh` = "0" schaltet zurück. Sicherheitsnetz: 3 Sperren (403/429) in
  30 min → 1 h automatisch normale Suche.
- Andere Sprachen zeigen bei Suchen mit Suchtext (z. B. "levis herren 501") kaum deutsche
  Artikel (es-ES 0/38, at 26/38), bei reinen Marken-/Kategorie-Suchen dagegen fast alle
  (es-ES, it-IT, pt-PT 28–34 von 35–38).
- `Kleiderschrank`-Abfragen (`/api/v2/wardrobe/...`) sind streng begrenzt: schon ~1 Abfrage/s
  zusätzlich zum Radar ergab HTTP 429.
- Nicht möglich (und nicht erlaubt): Artikel abfangen, BEVOR der Verkäufer sie veröffentlicht
  (Entwürfe sind privat). Artikel-IDs fortlaufend abzufragen geht auch nicht (~110 neue IDs/s).
