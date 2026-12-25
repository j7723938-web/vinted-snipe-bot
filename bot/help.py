"""/help - small tutorial with one page per topic (select menu)."""

from __future__ import annotations

import discord

COLOR = discord.Color.from_rgb(20, 160, 133)

# key -> (emoji, title, text)
PAGES: dict[str, tuple[str, str, str]] = {
    "start": ("👋", "Erste Schritte", (
        "Der Bot meldet neue Vinted-Artikel, **sobald sie online gehen**. Einrichten musst du nichts.\n\n"
        "**1️⃣ Treffer ansehen, ohne Einrichtung**\n"
        "Schau in die **öffentlichen Treffer-Kanäle**. Dort postet der Bot laufend für alle.\n\n"
        "**2️⃣ Eigene Suche (freiwillig)**\n"
        "Auf vinted.de suchen → Link kopieren → `/filter_neu`. "
        "Die Treffer kommen in deinen **privaten Kanal**, den nur du siehst.\n\n"
        "**3️⃣ Setup (freiwillig)**\n"
        "`/setup` → Vinted-Konto (für 🚀 💸 ❤️).\n\n"
        "Wähle unten ein Thema, um mehr zu erfahren 👇")),
    "filter": ("🔎", "Eigene Filter", (
        "Eigene Filter sind **freiwillig**. Die öffentlichen Treffer-Kanäle siehst du auch ohne.\n\n"
        "`/filter_neu link name [max_preis] [ziel]` - neuer Filter aus einem Vinted-Such-Link\n"
        "`/filter_liste` - deine Filter; einen auswählen → **⏸️ Anhalten**, **✏️ Bearbeiten**, **🗑️ Löschen**\n\n"
        "💡 **Tipps**\n"
        "• Filter auf vinted.de genau einstellen (Größe, Zustand, Preis) - der Link übernimmt alles.\n"
        "• `max_preis` wirft zusätzlich alles über diesem Preis raus.\n"
        "• `ziel`: Standard ist dein **privater Kanal**. Lieber Privatnachricht? `ziel:Privatnachricht an mich`.\n"
        "• Kanal weg? `/einstellungen` → 🔒 **Mein Treffer-Kanal**.\n"
        "• Pro Person gibt es eine Höchstzahl an Filtern, damit der Bot für alle schnell bleibt.")),
    "treffer": ("📦", "Treffer & Knöpfe", (
        "Unter jedem Treffer gibt es Knöpfe:\n"
        "🚀 **Autobuy** - öffnet auf **deinem aktiven** Vinted-Konto die Kasse (mit deiner Abholstelle) und zeigt "
        "**Jetzt bezahlen**. Bezahlen tust **du selbst** (3D-Secure) - der Bot kauft nie ohne dich.\n"
        "❤️ **Favorit** - setzt den Artikel auf deinem Vinted-Konto auf die Favoriten (nochmal = entfernen)\n"
        "💸 **Angebot** - x % günstiger (z. B. 10) oder fester Preis (45€) an den Verkäufer\n"
        "🚫 **Verkäufer sperren** - in deinem Kanal taucht er nicht mehr auf. Liste/Freigeben: `/einstellungen`")),
    "konto": ("🛠️", "Setup: Konten & Schlüssel", (
        "`/setup` - ein Menü für alles. **Nichts ist Pflicht:**\n"
        "• ➕ **Vinted-Konto hinzufügen** - für 🚀 Autobuy, ❤️, 💸, /relist, /gewinn, Nachrichten-Meldungen. "
        "Du kannst **mehrere Konten** hinterlegen.\n"
        "• 📍 **Abholstelle** - einmal pro Land (Test-Kasse, es wird **nichts** gekauft)\n"
        "• ♻️ neu verknüpfen · 🗑️ entfernen · ❓ Anleitung\n\n"
        "`/konto` - **aktives Konto wechseln** (damit arbeiten Autobuy & Co.)\n"
        "`/relist link` - eigenen Artikel löschen und neu hochladen (wieder oben bei „Neu“)\n\n"
        "**Vinted-Schlüssel holen:** vinted.de im **privaten Fenster** einloggen → F12 → Anwendung/Speicher → "
        "Cookies → Wert von `refresh_token_web` kopieren. Fenster danach **ohne Ausloggen** schließen.")),
    "benachrichtigungen": ("⚙️", "Einstellungen & Meldungen", (
        "`/einstellungen` - alles auf einen Blick, mit Knöpfen:\n"
        "• 💬 **Nachrichten** - Privatnachricht, wenn dir jemand auf Vinted schreibt\n"
        "• 💰 **Verkäufe** - Privatnachricht, wenn du etwas verkauft hast\n"
        "• 📦 **Filter-Treffer an/aus** - alle deine Filter auf einmal anhalten bzw. wieder starten\n"
        "• 🔒 **Mein Treffer-Kanal** - anlegen / wiederfinden\n"
        "• 🚫 **Gesperrte Verkäufer** - Liste, wieder freigeben\n\n"
        "Nachrichten und Verkäufe brauchen ein Vinted-Konto (`/setup`). Der Bot **liest nur**. Damit Privatnachrichten "
        "ankommen: Discord → Server → Datenschutz → **Direktnachrichten erlauben**.")),
    "gewinn": ("💰", "Gewinn", (
        "`/gewinn [konto]` - **Verkäufe** minus **Einkäufe** für diesen Monat, letzten Monat und dieses Jahr "
        "(Stornos zählen nicht, Versand/Kosten außerhalb von Vinted kennt der Bot nicht - ein Richtwert).")),
    "markt": ("🛡️", "Admin (nur Owner)", (
        "Alles unter **`/admin …`** - sehen nur Mitglieder mit Administrator-Recht:\n"
        "`tutorial` - Tutorial in #tutorial neu schreiben\n"
        "`funktion` - Funktion für alle an/aus („vorübergehend nicht verfügbar“)\n\n"
        "-# Wer `/admin` sehen darf, stellst du unter Servereinstellungen → Integrationen → Bot ein.")),
}


def page_embed(key: str) -> discord.Embed:
    emoji, title, text = PAGES.get(key, PAGES["start"])
    embed = discord.Embed(title=f"{emoji} {title}", description=text, color=COLOR)
    embed.set_footer(text="Tipp: Tippe / im Chat, dann siehst du alle Befehle mit Erklärung.")
    return embed


ADMIN_PAGES = {"markt"}  # nur Admins/Owner sehen diese Seiten


class HelpSelect(discord.ui.Select):
    def __init__(self, current: str = "start", admin: bool = False) -> None:
        self.admin = admin
        options = [discord.SelectOption(label=title, value=key, emoji=emoji, default=(key == current))
                   for key, (emoji, title, _t) in PAGES.items() if admin or key not in ADMIN_PAGES]
        super().__init__(placeholder="Thema wählen …", options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        key = self.values[0]
        if key in ADMIN_PAGES and not self.admin:
            key = "start"
        await interaction.response.edit_message(embed=page_embed(key), view=HelpView(key, self.admin))


class HelpView(discord.ui.View):
    def __init__(self, current: str = "start", admin: bool = False) -> None:
        super().__init__(timeout=900)
        self.add_item(HelpSelect(current, admin))
