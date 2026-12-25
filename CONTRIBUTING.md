# Mitmachen

Danke für dein Interesse! Pull Requests und Issues sind willkommen.

## Entwicklungsumgebung

```bash
# Backend
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # Werte eintragen
uvicorn backend.main:app --reload

# Dashboard (zweites Terminal)
cd frontend
npm install
npm run dev                     # http://localhost:5173, /api geht an :8000
```

## Vor einem Pull Request

- `pytest -q` muss grün sein, für neue Funktionen bitte Tests ergänzen.
- `cd frontend && npm run build` muss ohne TypeScript-Fehler durchlaufen.
- Keine Tokens, Cookies, Passwörter oder persönlichen Daten committen.

## Grenzen des Projekts

Folgende Beiträge werden **nicht** angenommen:

- Umgehen von Vinteds Bot-Schutz (Captcha-Dienste, TLS-/Fingerprint-Tricks,
  Proxy- oder IP-Rotation)
- Automatisches Bezahlen ohne Bestätigung durch den Nutzer
- Massenhaftes Abfragen, das Vinteds Server belastet
