"""
Optional, opt-in extension point - NOT wired into the default poll path.

`VintedClient` already has a two-tier resilience strategy (JSON API, then an
HTML-page fallback) that covers the vast majority of cases without the
overhead of a full browser. Playwright is a comparatively heavy dependency
(hundreds of MB of Chromium + noticeably more RAM/CPU per fetch), which
matters on a Raspberry Pi 4B - so it's kept here as a separate, disabled-by-
default module rather than something that always runs.

This is a rendering aid for pages that require JS execution, not an
anti-detection tool: no stealth plugins, no fingerprint spoofing. If you
still get blocked with this, that's the same signal as before - slow down,
don't reach for evasion tooling.

To actually use this:
  1. `pip install -r requirements-playwright.txt && playwright install chromium`
  2. Set `USE_PLAYWRIGHT_FALLBACK=true` in `.env`
  3. Wire a call to `fetch_rendered_catalog_html()` into
     `VintedClient._search_html_fallback` (or call it directly) as a third
     tier, after the plain HTML fallback also fails.
"""

from __future__ import annotations

import logging

from config import get_settings

logger = logging.getLogger("scraper.playwright_fetcher")


async def fetch_rendered_catalog_html(url: str, *, wait_selector: str = "body") -> str:
    """Loads `url` in headless Chromium and returns the fully rendered HTML.

    Raises `RuntimeError` if Playwright isn't installed or the feature flag
    is off, so callers fail loudly instead of silently doing nothing.
    """
    if not get_settings().use_playwright_fallback:
        raise RuntimeError(
            "Playwright fallback is disabled (USE_PLAYWRIGHT_FALLBACK=false). "
            "Enable it in .env only if the aiohttp-based client keeps failing."
        )

    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise RuntimeError(
            "Playwright is not installed. Run: "
            "pip install -r requirements-playwright.txt && playwright install chromium"
        ) from exc

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.goto(url, wait_until="networkidle", timeout=30_000)
            await page.wait_for_selector(wait_selector, timeout=10_000)
            html = await page.content()
            return html
        finally:
            await browser.close()
