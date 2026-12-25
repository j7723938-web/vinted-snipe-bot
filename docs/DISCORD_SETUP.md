# Discord einrichten

## 1. Bot erstellen

1. Gehe zum [Discord Developer Portal](https://discord.com/developers/applications).
2. **New Application** → einen Namen vergeben (z. B. "Vinted Monitor").
3. Im Menü links auf **Bot** → **Add Bot**.
4. Bei **Privileged Gateway Intents** ist für dieses Projekt keine der
   privilegierten Intents (Presence/Server Members/Message Content)
   notwendig - der Bot sendet nur Nachrichten und reagiert auf Button-Klicks.
5. Unter **Token** → **Reset Token** → Token kopieren. Das ist der Wert für
   `DISCORD_BOT_TOKEN` in `.env`. **Niemals committen oder teilen.**

## 2. Bot einladen

1. Im Menü links auf **OAuth2** → **URL Generator**.
2. Scopes: `bot` und `applications.commands` (für die Slash-Befehle).
3. Bot Permissions: `View Channels`, `Send Messages`, `Embed Links`,
   `Read Message History`, dazu **`Manage Webhooks`** (schneller Versand über
   mehrere Webhooks je Kanal) und **`Manage Channels`** (private
   Treffer-Kanäle der Mitglieder).
4. Die generierte URL öffnen, Server auswählen, bestätigen.

## 3. IDs herausfinden

Discord-Entwicklermodus aktivieren: **Nutzereinstellungen → Erweitert →
Entwicklermodus**. Danach kannst du per Rechtsklick "ID kopieren" auf:

- **Server** → das ist deine `DISCORD_GUILD_ID`
- **Kanal** → das ist deine `DISCORD_DEFAULT_CHANNEL_ID` (oder die
  `discord_channel_id` eines einzelnen Filters, falls du pro Filter einen
  eigenen Kanal willst)

## 4. Konfigurieren

In `.env`:

```
DISCORD_BOT_TOKEN=dein-token
DISCORD_GUILD_ID=123456789012345678
DISCORD_DEFAULT_CHANNEL_ID=123456789012345678
```

Danach Backend starten/neustarten (`docker compose up -d --build backend`).
Im Dashboard unter **Einstellungen → Discord** kannst du Guild-/Kanal-ID
auch später ändern (der Bot-Token selbst kann dort ebenfalls aktualisiert
werden, ein neuer Login des Bots mit neuem Token braucht aber einen
Container-Neustart - siehe `docs/SCRAPING_NOTES.md`).

Mit **Testnachricht senden** (Einstellungen-Seite) prüfst du, ob Token und
Kanal-ID zusammenpassen, ohne auf ein echtes Inserat zu warten.

## Webhook statt Bot (optional)

Wenn du nur Benachrichtigungen ohne Knöpfe brauchst, reicht
auch ein einfacher Discord-Webhook (**Kanal-Einstellungen → Integrationen →
Webhooks**). Die URL kannst du unter `DISCORD_WEBHOOK_URL` hinterlegen -
aktuell wird sie nur gespeichert, der Versand läuft im Moment ausschließlich
über den Bot-Client (`bot/notifier.py`), da die interaktiven Buttons eine
echte Bot-Verbindung brauchen. Ein reiner Webhook-Versandpfad (ohne Buttons,
dafür ganz ohne laufenden Bot-Prozess) ist ein guter nächster Ausbauschritt,
falls du das brauchst.

## Bot-Token im Dashboard setzen

Unter **Einstellungen → Discord** den Token einfügen und auf „Speichern & Bot verbinden“ klicken.
Der Bot verbindet sich sofort (kein Neustart). Ein ungültiger Token wird abgelehnt und
nicht gespeichert; ein bereits laufender Bot bleibt dann verbunden. Der Token wird
verschlüsselt in der Datenbank abgelegt und hat Vorrang vor `DISCORD_BOT_TOKEN` aus der `.env`.
Der Standard-Kanal aus den Einstellungen wird ebenfalls live verwendet.
