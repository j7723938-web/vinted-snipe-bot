"""Diagnose:
    docker compose exec backend python -m scraper.debug_fetch nike de
    docker compose exec backend python -m scraper.debug_fetch "https://www.vinted.de/catalog?brand_ids[]=53"
Prüft die neue JSON-Suche (svc-catalogue) und die HTML-Seite und zeigt die ersten Treffer.
"""
from __future__ import annotations

import asyncio
import sys

import aiohttp

from filters.vinted_url import country_from_url, normalize_vinted_url
from scraper.parser import parse_items
from scraper.vinted_client import VintedClient, resolve_domain


def _show(title: str, raw: list[dict], country: str) -> None:
    parsed = parse_items(raw, country=country)
    print(f"\n== {title}: {len(raw)} Rohdaten, {len(parsed)} Inserate erkannt")
    for p in parsed[:5]:
        print(f"  - {p.title[:50]!r} | {p.price_amount} {p.price_currency} (gesamt {p.total_price}) | "
              f"Marke={p.brand} Größe={p.size} Zustand={p.condition} | Verkäufer={p.seller_login} | {p.url}")


async def main(arg: str, country: str) -> None:
    source_url = ""
    search_text = arg
    if arg.startswith("http") or arg.startswith("www.") or "vinted." in arg:
        source_url = normalize_vinted_url(arg)
        country = country_from_url(source_url) or country
        search_text = ""
    domain = resolve_domain(country)
    print(f"Land={country} Domain={domain} Suchtext={search_text!r} Link={source_url or '-'}")

    async with aiohttp.ClientSession() as session:
        client = VintedClient(session)
        try:
            raw = await client.search(country=country, search_text=search_text, price_from=None, price_to=None,
                                      source_url=source_url)
            _show(f"search() über {client.last_source}", raw, country)
        except Exception as exc:
            print("search() FEHLER:", type(exc).__name__, exc)

        try:
            raw = await client._search_html(domain=domain, source_url=source_url,
                                            plain=[("search_text", search_text)], country=country)
            _show("HTML-Fallback", raw, country)
        except Exception as exc:
            print("HTML-Fallback FEHLER:", type(exc).__name__, exc)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "", sys.argv[2] if len(sys.argv) > 2 else "de"))
