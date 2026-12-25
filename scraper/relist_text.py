"""Neue Beschreibung für das Neu-Hochladen (/relist, Dashboard "Neu hochladen").

Vinted löscht ein neu eingestelltes Inserat als "doppeltes Angebot", wenn die Beschreibung
(fast) gleich ist wie bei einem gerade gelöschten Artikel (live passiert 22.11. mit Levi's 501,
obwohl Fotos frisch hochgeladen wurden). Darum bekommt jeder Relist eine umformulierte Beschreibung:

1. Lokale KI (Bot-KI) formuliert neu. Geprüft wird streng: alle Zahlen (Maße, Größen, Preise),
   alle #Hashtags und die Marke müssen erhalten bleiben, Länge ähnlich, Text wirklich anders.
2. Klappt das nicht (KI aus/belegt/Prüfung nicht bestanden): feste Umstellung ohne KI -
   Sätze/Zeilen neu angeordnet, gängige Wörter durch gleichbedeutende ersetzt, Aufzählungszeichen
   gewechselt. Fakten bleiben dabei Wort für Wort erhalten.
"""

from __future__ import annotations

import difflib
import logging
import random
import re
import zlib

logger = logging.getLogger(__name__)

MAX_SIMILARITY = 0.72          # darüber gilt der Text als "zu gleich"
MAX_LEN = 2000                 # Vinted-Grenze für Beschreibungen (sicherheitshalber)
_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
_TAG_RE = re.compile(r"#[\wäöüÄÖÜß]+")

SYSTEM = ("Du formulierst Vinted-Artikelbeschreibungen um. Antworte nur mit der neuen Beschreibung "
          "im Feld text, ohne Einleitung oder Kommentar.")
PROMPT = """Schreibe diese Artikelbeschreibung mit ANDEREN Worten und in anderer Satzreihenfolge neu.
Regeln:
- Gleiche Sprache wie das Original, gleiche Anrede (du/Sie) und lockerer Ton wie ein privater Verkäufer.
- Natürliche, einfache Wörter - keine gestelzten oder erfundenen Begriffe.
- ALLE Fakten unverändert übernehmen: jede Zahl (Maße, Größen, Längen), Marke, Modell, Zustand, Mängel, Versand-Hinweise.
- Nichts erfinden, nichts weglassen, keine Werbesprüche, keine neuen Emojis.
- Hashtags (#...) unverändert am Ende behalten.
- Ähnliche Länge wie das Original.

Titel des Artikels: {title}

Original-Beschreibung:
\"\"\"
{text}
\"\"\""""

# gleichbedeutende Wörter (deutsch), grammatisch austauschbar - beidseitig nutzbar
_SYNONYMS = [
    ("super Zustand", "top Zustand"), ("sehr gutem Zustand", "top Zustand"), ("wie neu", "neuwertig"),
    ("kaum getragen", "wenig getragen"), ("selten getragen", "wenig getragen"),
    ("gerne", "gern"), ("anschreiben", "melden"), ("Nachfragen", "Fragen"), ("Angeboten", "Preisvorschlägen"),
    ("Nichtraucherhaushalt", "rauchfreier Haushalt"), ("Haushalt", "Zuhause"),
    ("Farbe", "Farbton"), ("Passform", "Schnitt"), ("Details", "Infos"), ("Maße", "Abmessungen"),
    ("selbstverständlich", "natürlich"), ("hochwertige", "gute"), ("öfters", "oft"), ("coole", "schöne"),
    ("in der Regel", "normalerweise"), ("schnell", "zügig"), ("sofort", "direkt"), ("Bundle", "Paket"),
    ("Ich verkaufe", "Hier gibt es"), ("Verkaufe", "Biete"),
]
_BULLETS = ["•", "-", "▪", "✓", "–"]


def similarity(a: str, b: str) -> float:
    norm = lambda s: re.sub(r"\s+", " ", s.lower()).strip()  # noqa: E731
    return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()


def _numbers(text: str) -> list[str]:
    return sorted(n.replace(",", ".") for n in _NUM_RE.findall(text))


def facts_kept(original: str, new: str, brand: str = "", title: str = "") -> bool:
    """Jede Zahl des Originals muss bleiben; neue Zahlen nur, wenn sie im Titel stehen (z. B. "501").
    Dazu alle Hashtags und die Marke (falls im Original)."""
    from collections import Counter

    old_n, new_n = Counter(_numbers(original)), Counter(_numbers(new))
    if old_n - new_n:                               # eine Zahl fehlt oder kommt seltener vor
        return False
    allowed_extra = set(_numbers(title))
    if any(n not in old_n and n not in allowed_extra for n in new_n):
        return False                                # erfundene Zahl (Maß, Größe ...)
    if set(t.lower() for t in _TAG_RE.findall(original)) - set(t.lower() for t in _TAG_RE.findall(new)):
        return False
    if brand and brand.lower() in original.lower() and brand.lower() not in new.lower():
        return False
    return True


def good_rewrite(original: str, new: str, brand: str = "", title: str = "") -> bool:
    if not new or not new.strip():
        return False
    ratio = len(new) / max(1, len(original))
    return (0.6 <= ratio <= 1.7 and len(new) <= MAX_LEN and facts_kept(original, new, brand, title)
            and similarity(original, new) < MAX_SIMILARITY)


def rearrange(text: str, seed: int | None = None) -> str:
    """Ohne KI: Absätze bleiben ganz (z. B. "Details:"-Liste), nur die mittleren Absätze wechseln
    die Reihenfolge, gängige Wörter werden durch gleichbedeutende ersetzt, Aufzählungszeichen
    gewechselt. Hashtags bleiben am Ende. Inhalt bleibt Wort für Wort gleich."""
    rnd = random.Random(seed)
    paragraphs = [p.strip("\n") for p in re.split(r"\n\s*\n", text.replace("\r", "")) if p.strip()]
    tags = [p for p in paragraphs if all(w.startswith("#") for w in p.split())]
    body = [p for p in paragraphs if p not in tags]
    if len(body) == 1 and body[0].count("\n") >= 2:   # ein Block ohne Leerzeilen -> Zeilen als Einheiten
        lines = body[0].split("\n")
        body = [lines[0]] + lines[1:]
        tags += [ln for ln in body if ln.strip() and all(w.startswith("#") for w in ln.split())]
        body = [ln for ln in body if ln not in tags]
    if len(body) > 2:
        middle = body[1:]
        rnd.shuffle(middle)
        body = [body[0]] + middle
    bullet = rnd.choice(_BULLETS)
    out = []
    for para in body:
        lines = []
        for ln in para.split("\n"):
            ln = re.sub(r"^\s*[•\-▪✓–*]\s+", f"{bullet} ", ln)
            for a, b in rnd.sample(_SYNONYMS, len(_SYNONYMS)):
                if rnd.random() < 0.5:
                    a, b = b, a
                ln = re.sub(rf"(?<!\w){re.escape(a)}(?!\w)", b, ln, count=1)
            lines.append(re.sub(r"  +", " ", ln).rstrip())
        out.append("\n".join(lines))
    result = "\n\n".join(out)
    if tags:
        result += "\n\n" + " ".join(" ".join(t.split()) for t in tags)
    return result[:MAX_LEN]


async def fresh_description(text: str, *, title: str = "", brand: str = "", ai=None) -> tuple[str, str]:
    """-> (neue Beschreibung, Methode "ki" | "umgestellt" | "unverändert")."""
    text = (text or "").strip()
    if not text:
        return text, "unverändert"
    if ai is not None and getattr(ai, "enabled", False):
        for attempt in range(2):
            try:
                new = await ai.generate_text(PROMPT.format(title=title[:150], text=text[:1800]), system=SYSTEM,
                                             timeout=180.0, max_tokens=min(900, len(text) // 2 + 200))
            except Exception:  # noqa: BLE001
                logger.exception("Relist: KI-Umformulierung fehlgeschlagen")
                break
            new = (new or "").strip().strip('"').strip()
            if good_rewrite(text, new, brand, title):
                logger.info("Relist: Beschreibung von der KI umformuliert (Ähnlichkeit %.2f)", similarity(text, new))
                return new, "ki"
            logger.info("Relist: KI-Vorschlag %d verworfen (Fakten/Ähnlichkeit nicht ok)", attempt + 1)
    best = text
    for seed in range(12):
        cand = rearrange(text, seed)
        if facts_kept(text, cand, brand, title) and similarity(text, cand) < similarity(text, best):
            best = cand
    logger.info("Relist: Beschreibung ohne KI umgestellt (Ähnlichkeit %.2f)", similarity(text, best))
    return best, "umgestellt" if best != text else "unverändert"


# -- Titel minimal ändern ---------------------------------------------------------------
# Neben der Beschreibung vergleicht Vinted auch den Titel. Er wird nur MINIMAL geändert, damit er
# in der Suche gleich gut gefunden wird: gleichbedeutende Kurzformen tauschen, Trennzeichen
# wechseln oder - wenn nichts davon passt - die letzten beiden Wörter (nicht die Marke) tauschen.
# Alle Wörter, Zahlen und die Marke bleiben erhalten.
TITLE_MAX_LEN = 100
_TITLE_SWAPS = [
    (r"\bGröße\b", "Gr."), (r"\bGr\.(?=\s|$)", "Größe"),
    (r"\bGrösse\b", "Gr."),
    (r"\bHerren\b", "Männer"), (r"\bMänner\b", "Herren"),
    (r"\bDamen\b", "Frauen"), (r"\bFrauen\b", "Damen"),
    (r"\bPullover\b", "Pulli"), (r"\bPulli\b", "Pullover"),
    (r"\bT-Shirt\b", "Tshirt"), (r"\bTshirt\b", "T-Shirt"), (r"\bT-shirt\b", "Tshirt"),
    (r"\bOversized\b", "Oversize"), (r"\bOversize\b", "Oversized"),
    (r"\s&\s", " und "), (r"\sund\s", " & "),
]
_TITLE_SEPS = [" - ", " | ", " – ", " · ", " / "]


def _title_ok(original: str, new: str, brand: str) -> bool:
    if not new or new == original or len(new) > max(TITLE_MAX_LEN, len(original)):
        return False
    if sorted(_numbers(original)) != sorted(_numbers(new)):
        return False
    b = brand.strip().lower()
    return not b or b not in original.lower() or b in new.lower()


def _title_variants(title: str, brand: str, rnd: random.Random) -> list[str]:
    out: list[str] = []
    for sep in _TITLE_SEPS:                                   # 1. Trennzeichen wechseln
        if sep in title:
            for other in rnd.sample(_TITLE_SEPS, len(_TITLE_SEPS)):
                if other != sep:
                    out.append(title.replace(sep, other))
                    break
    swaps = rnd.sample(_TITLE_SWAPS, len(_TITLE_SWAPS))
    for pat, repl in swaps:                                   # 2. eine Kurzform tauschen
        new = re.sub(pat, repl, title, count=1)
        if new != title:
            out.append(new)
    words = title.split()                                     # 3. letzte zwei Wörter tauschen
    brand_words = {w.lower() for w in brand.split()}
    if len(words) >= 3 and not {words[-1].lower(), words[-2].lower()} & brand_words:
        out.append(" ".join(words[:-2] + [words[-1], words[-2]]))
    if len(words) >= 2:                                       # 4. Notlösung: Trennstrich vor dem letzten Wort
        out.append(" ".join(words[:-1]) + " - " + words[-1])
    return out


def fresh_title(title: str, brand: str = "", seed: int | None = None) -> str:
    """Titel mit minimaler Änderung (gleiche Wörter/Zahlen/Marke). Unverändert, wenn nichts passt."""
    title = " ".join((title or "").split())
    if not title:
        return title
    # fester Startwert je Titel -> Vorschau in Discord = tatsächlich hochgeladener Titel
    rnd = random.Random(zlib.crc32(title.encode()) if seed is None else seed)
    for cand in _title_variants(title, brand, rnd):
        cand = " ".join(cand.split())
        if _title_ok(title, cand, brand):
            logger.info("Relist: Titel leicht geändert: %r -> %r", title, cand)
            return cand
    return title
