# Autobuy & Kontoverknüpfung

Stand: 08.11.2026

## Was es macht

1. **`/setup` in Discord:** Jeder Discord-Nutzer verknüpft sein **eigenes**
   Vinted-Konto. Dazu fügt er in einem privaten Formular das Cookie
   `refresh_token_web` ein. Gespeichert wird es verschlüsselt pro Discord-ID
   (Tabelle `vinted_links`). Der Bot erneuert jede Sitzung selbst. Weitere
   Befehle: `/konto` (Status), `/trennen`.
2. **`/abholstelle link:<Artikel-Link>`:** Öffnet eine Test-Kasse auf diesem
   Artikel. Es wird **nichts gekauft**, Vinted legt aber wie beim normalen
   Kaufen-Knopf einen Chat mit dem Verkäufer an. Der Bot zeigt die
   Abholstellen aus Vinteds Antwort als Auswahlliste und speichert die Wahl
   für das Land des Verkäufers. Das macht man einmal pro Land, aus dem man
   kaufen will.
3. **🚀 Autobuy-Knopf** (20.–22.11. hieß er „💳 Zur Kasse“) unter jedem
   Treffer: Er legt die Kauf-Anfrage auf dem Konto **dessen an, der klickt**
   (wie Vinteds eigener „Kaufen“-Knopf: `POST /messaging/main/inquiries`,
   danach Kasse), setzt die gespeicherte Abholstelle und antwortet **sofort im
   Kanal (nur für den Klickenden sichtbar)** mit dem Knopf *Zum Kauf (Chat öffnen)* (im Chat „Kaufen“ tippen; ein direkter Kassen-Link `/checkout?order_id=…` ohne purchase_id lädt endlos – live getestet 20.11.);
   zusätzlich als Privatnachricht. Der Link öffnet die Kasse im eigenen
   Chrome/der App, bezahlt wird dort selbst mit 3D-Secure. Einen reinen Link,
   der ohne diese Anfrage direkt die Kasse öffnet, gibt es bei Vinted nicht
   (Web-Code 20.11. geprüft).
4. **Autobuy pro Filter:** Höchstpreis plus Discord-ID des Käufers. Bei
   einem Treffer unter dem Preis passiert dasselbe automatisch, noch vor der
   normalen Discord-Nachricht. Danach bekommt der Käufer die DM.

## Ablauf (aus Vinteds eigenem Web-Code)

| Schritt | Anfrage |
|---|---|
| Kauf-Anfrage | `POST https://api.vinted.de/messaging/main/inquiries` (neuer API-Server, **ohne** `/api/v2`, Header `Platform: web`, `X-Next-App: marketplace-web`) `{"item_ids":["<id>"],"receiver_id":"<verkäufer>"}` (receiver_id als **Text**) → `transaction_id`, `conversation_id` |
| Kasse anlegen | `POST /api/v2/purchases/checkout/build` `{"purchase_items":[{"id":<transaction_id>,"type":"transaction"}]}` → `checkout.id` |
| Abholstelle setzen | `PUT /api/v2/purchases/<checkout.id>/checkout` `{"components":{"shipping_pickup_options":{"pickup_type":..},"shipping_pickup_details":{"rate_uuid":..,"point_code":..,"point_uuid":..}}}` |
| Bezahl-Link | `https://www.vinted.de/checkout?purchase_id=<checkout.id>&order_id=<transaction_id>&order_type=transaction` |

Header: Cookies `access_token_web`/`refresh_token_web`/`anon_id`,
`X-CSRF-Token` (Konstante aus dem Web-Bundle, überschreibbar über
`VINTED_CSRF_TOKEN` in `.env`), `X-Anon-Id`, `Locale`.

**Unsicher, bitte beachten:** Vinteds Kassen-Antwort ist nicht öffentlich
dokumentiert und ließ sich ohne eingeloggtes Konto nicht ansehen. Versand,
Zahlungsmethode und Abholstellen werden deshalb heuristisch aus der Antwort
gelesen. Der Bot speichert den *Aufbau* jeder neuen Antwort, nur die
Feldnamen und keine Werte (also keine Namen, Adressen oder Tokens), in
`/app/data/checkout_structure.json`. Damit lässt sich die Auslesung gezielt
anpassen:
`docker compose exec backend cat /app/data/checkout_structure.json`

**Stand 13.11.2026:** Die alte Adresse `/api/v2/messaging/main/inquiries`
liefert 404. `checkout/build` wird von Vinteds Bot-Schutz (DataDome) oft mit
einem Captcha (HTTP 403) blockiert. Das wird bewusst **nicht** umgangen.
Dann gilt der Kauf trotzdem als angefragt: Die DM verlinkt den Chat mit dem
Verkäufer (`/inbox/<conversation_id>`). Dort auf **Kaufen** tippen, die
Kasse öffnet sich im eigenen Browser, Abholstelle wählen und bezahlen.
`/abholstelle` funktioniert in diesem Fall nicht.

## Schutzmechanismen

- Jeder kauft nur mit **seinem eigenen** Konto. Optional begrenzt die
  Freigabeliste im Dashboard, wer `/setup` nutzen darf (leer = alle).
- Autobuy greift nur, wenn ein **Höchstpreis** gesetzt ist, und höchstens
  **N-mal pro 24 h und Person** (Standard 5, einstellbar).
- Jeder Artikel wird nur einmal vorbereitet. Ein zweiter Klick liefert
  denselben Link.
- Per Backup-Import kommen Filter immer mit *Autobuy aus* zurück.
- Alle Vorgänge stehen in der Tabelle `purchase_attempts` und im Dashboard
  unter *Letzte Kaufvorgänge*.

## Risiken, bitte lesen

- **Vinteds AGB verbieten automatisierte Kauf-Bots.** Es kann passieren,
  dass Vinted dein Konto verwarnt oder sperrt. Nutzung auf eigenes Risiko.
- Eine angelegte Kauf-Anfrage öffnet einen Chat mit dem Verkäufer, so wie
  der normale Kaufen-Knopf auf Vinted auch. Zu breite Autobuy-Filter
  erzeugen deshalb viele Chats. Halte die Preisgrenze eng.
- **Token-Rotation:** Vinted tauscht den `refresh_token_web` bei jeder
  Erneuerung aus. Benutzt der Browser danach seinen alten Token (oder
  loggst du dich dort aus), sperrt Vinted die Sitzung. Hol den Token
  deshalb aus einem privaten Fenster und schließe es danach, **ohne dich
  auszuloggen**.
- Alles hier beruht auf nicht dokumentierten, internen Schnittstellen.
  Vinted kann sie jederzeit ändern. Schlägt etwas fehl, steht die genaue
  Fehlermeldung in Discord und im Log.

**Stand 13.11.2026 – Ein-Klick-Bezahlen:** Wenn die Kasse über den Bot blockiert ist,
enthält die DM jetzt den Knopf **💳 Jetzt bezahlen**. Er führt direkt zu
`/checkout?order_id=<transaction_id>&order_type=transaction` (Vinteds eigene Kassen-Route
aus dem Web-Code). Dein Browser öffnet die Kasse, dort Abholstelle prüfen und bezahlen.
Noch nicht mit einem echten Konto getestet. Lädt die Seite nicht, hilft der Knopf
**💬 Chat (Ersatz)** wie bisher. Vinted schlägt in der Kasse automatisch die zuletzt
benutzte Abholstelle vor, deshalb ist `/abholstelle` dann nicht nötig.

## Knöpfe ❤️ Favorit / 💸 Angebot (20.11.2026, noch nicht live getestet)
Unter jedem Discord-Treffer (ersetzen den alten „Merken“-Knopf; alte Nachrichten mit `save_listing:` merken weiter im Dashboard).
Beides läuft über das eigene /setup-Konto des Klickers (`scraper/item_actions.py`, Klick-Verarbeitung `bot/client.py`).
- ❤️ `fav_listing:<id>` → `POST /api/v2/user_favourites/toggle` `{"type":"item","user_favourites":[id]}` (Umschalter).
- 💸 `offer_listing:<id>` → Fenster „wie viel % günstiger“ (1–80 %, oder fester Preis „45€“) → `POST api.<tld>/messaging/main/inquiries`
  (wie Autobuy) → `POST /api/v2/transactions/<tx>/offer_requests`; Nutzlast geraten, 3 Formen werden probiert,
  Antworten in `account_manager_structure.json` (`buyer_offer_request`, `buyer_offer_error_*`).

**Stand 22.11.2026:** Live erneut geprüft: `checkout/build` liefert vom Server
weiterhin immer das DataDome-Captcha (`{"url": "https://geo.captcha-delivery.com/interstitial/..."}`),
auch bei Wiederholung. Vinteds Web-Code nutzt unverändert dieselbe Adresse; einen Link,
der die Kasse ohne `purchase_id` öffnet, gibt es nicht. Klappt `build` doch einmal, setzt der Bot
die gespeicherte Abholstelle und schickt „Jetzt bezahlen“ (dann nur noch 3D-Secure).
