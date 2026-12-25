"""Helpers for filters that are defined by a pasted Vinted search link.

Pure functions, no I/O. The link is the *search* the user built on vinted.*
(brand, size, category, price ... all encoded in the query string) - we
simply re-run that same public search and report new results.
"""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

COUNTRY_DOMAINS: dict[str, str] = {
    "de": "vinted.de", "at": "vinted.at", "fr": "vinted.fr", "be": "vinted.be",
    "nl": "vinted.nl", "es": "vinted.es", "it": "vinted.it", "pt": "vinted.pt",
    "pl": "vinted.pl", "cz": "vinted.cz", "sk": "vinted.sk", "lt": "vinted.lt",
    "lv": "vinted.lv", "ee": "vinted.ee", "se": "vinted.se", "dk": "vinted.dk",
    "fi": "vinted.fi", "ro": "vinted.ro", "hu": "vinted.hu",
    "gb": "vinted.co.uk", "uk": "vinted.co.uk", "us": "vinted.com", "com": "vinted.com",
}

# "uk" and "com" are aliases; map hosts back to the canonical code.
_HOST_TO_COUNTRY: dict[str, str] = {}
for _code, _host in COUNTRY_DOMAINS.items():
    _HOST_TO_COUNTRY.setdefault(_host, _code)
_HOST_TO_COUNTRY["vinted.co.uk"] = "gb"
_HOST_TO_COUNTRY["vinted.com"] = "us"


# Not search filters, and "search_id" makes Vinted answer 500 when repeated.
_DROP_KEYS = {"search_id", "time", "page", "per_page", "disabled_personalization"}


def dedupe_query(query: str) -> str:
    """Removes repeated plain keys (keeps the first) and tracking keys.
    List keys (``brand_ids[]=1&brand_ids[]=2``) may repeat, exact duplicates are dropped."""
    from urllib.parse import parse_qsl, urlencode

    seen_plain: set[str] = set()
    seen_pairs: set[tuple[str, str]] = set()
    out: list[tuple[str, str]] = []
    for key, value in parse_qsl(query, keep_blank_values=False):
        if key in _DROP_KEYS:
            continue
        is_list = key.endswith("[]") or key.endswith("_ids")
        if (key, value) in seen_pairs or (not is_list and key in seen_plain):
            continue
        seen_pairs.add((key, value))
        seen_plain.add(key)
        out.append((key, value))
    return urlencode(out, safe="[],")


def normalize_vinted_url(raw: str) -> str:
    """Returns a clean https URL for a Vinted catalog search, or raises ValueError."""
    value = (raw or "").strip()
    if not value:
        return ""
    # Link pasted twice ("...newest_firsthttps://www.vinted.de/catalog?...") or
    # with text around it: keep only the first link.
    value = value.split()[0]
    second = value.find("http", 1)
    if second > 0:
        value = value[:second]
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host not in _HOST_TO_COUNTRY:
        raise ValueError("Das ist kein Vinted-Link (z. B. https://www.vinted.de/catalog?...)")
    if not parts.path.startswith("/catalog"):
        raise ValueError("Bitte einen Link einer Vinted-Suche/Kategorie einfügen (muss mit /catalog beginnen)")
    return urlunsplit(("https", f"www.{host}", parts.path, dedupe_query(parts.query), ""))


def country_from_url(url: str) -> str | None:
    host = (urlsplit(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return _HOST_TO_COUNTRY.get(host)
