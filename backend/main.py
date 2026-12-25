"""
FastAPI entrypoint. Ties the whole system together:

  init DB -> shared aiohttp session -> Discord bot (as a background task in
  the SAME event loop) -> PollerService (one task per active filter) -> API
  routers on top, all sharing one process/one loop.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

import aiohttp
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from backend.api import auth, backup, favorites, logs, settings_api, vinted_api
from backend.api import filters as filters_api
from backend.api import status as status_api
from backend.auth.security import decrypt_secret
from backend.auth.session import SessionRenewMiddleware
from backend.core.logging_config import log_flush_worker, setup_logging
from backend.core.rate_limit import limiter
from bot.manager import BotManager
from bot.notifier import NotificationService
from config import get_settings
from config.runtime import get_override
from database.session import init_db
from scraper.account import AccountRegistry
from scraper.account_watch import AccountWatcher
from scraper.block_guard import get_guard, install_log_filter
from scraper.buyer import BuyerService
from scraper.managed_accounts import AccountManager
from scraper.poller import PollerService
from scraper.vinted_client import VintedClient

settings = get_settings()
logger = logging.getLogger("backend.main")


async def resolve_bot_token() -> str:
    """Token saved in the dashboard wins; the .env value is the fallback."""
    stored = await get_override("discord_bot_token")
    if stored:
        try:
            return decrypt_secret(stored)
        except RuntimeError:
            logger.exception("Could not decrypt the Discord token saved in the dashboard - falling back to .env")
    return settings.discord_bot_token


async def _cancel(task: asyncio.Task | None) -> None:
    if task is None:
        return
    task.cancel()
    with suppress(asyncio.CancelledError, Exception):
        await task


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    logger.info("Starting %s (%s environment)", settings.app_name, settings.environment)

    await init_db()
    log_task = asyncio.create_task(log_flush_worker(), name="log-flush-worker")

    # Sperr-Ruhe: after repeated HTTP 403 the bot stops ALL requests to Vinted for
    # a few hours instead of hammering it (scraper/block_guard.py).
    install_log_filter()
    block_guard = get_guard()
    # One shared connector -> connection pooling + keep-alive for every scraper request.
    http_session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(
        limit=100, limit_per_host=40, ttl_dns_cache=3600, keepalive_timeout=75, enable_cleanup_closed=True),
        trace_configs=[block_guard.trace_config()])
    vinted_client = VintedClient(http_session)

    # Separate session WITHOUT a cookie jar for linked accounts: their login cookies
    # are sent explicitly per request and never leak into the anonymous scraping session.
    account_session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(),
                                            trace_configs=[block_guard.trace_config()])
    registry = AccountRegistry(account_session, csrf_token=settings.vinted_csrf_token)
    buyer = BuyerService(registry)
    keepalive_task = asyncio.create_task(registry.keepalive_loop(), name="vinted-keepalive")
    # Accounts linked by Discord users via /setup (used by /relist, /gewinn, notifications)
    account_manager = AccountManager(account_session, csrf_token=settings.vinted_csrf_token)
    manager_keepalive = asyncio.create_task(account_manager.keepalive_loop(), name="account-keepalive")

    bot_manager = BotManager(buyer=buyer, vinted=vinted_client)
    notification_service = NotificationService(bot_manager)
    account_watcher = AccountWatcher(account_manager, notification_service)
    account_watcher.registry = registry          # DMs for each user's own /setup account
    account_watch_task = asyncio.create_task(account_watcher.loop(), name="account-notify")
    bot_manager.account_manager = account_manager
    bot_manager.account_watcher = account_watcher
    poller = PollerService(vinted_client, notification_service, buyer=buyer)
    bot_manager.poller = poller

    bot_task: asyncio.Task | None = None
    webhook_task: asyncio.Task | None = None
    try:
        token = await resolve_bot_token()
        if token:
            # In the background with retries, so a slow network at boot never
            # leaves the bot offline for good (and never blocks startup).
            bot_task = asyncio.create_task(bot_manager.start_with_retry(token), name="discord-login")
        else:
            logger.warning("No Discord bot token set - enter it in the dashboard under Einstellungen")

        await poller.start()
        webhook_task = asyncio.create_task(notification_service.webhook_warmup_loop(), name="webhook-warmup")

        app.state.http_session = http_session
        app.state.vinted_client = vinted_client
        app.state.bot_manager = bot_manager
        app.state.notification_service = notification_service
        app.state.poller = poller
        app.state.buyer = buyer
        app.state.account_manager = account_manager
        app.state.account_watcher = account_watcher
        app.state.block_guard = block_guard

        logger.info("Startup complete")
        yield
    finally:
        logger.info("Shutting down...")
        await poller.stop_all()
        await _cancel(webhook_task)
        await _cancel(bot_task)
        await bot_manager.stop()
        for task in (keepalive_task, account_watch_task, manager_keepalive):
            await _cancel(task)
        await http_session.close()
        await account_session.close()
        await _cancel(log_task)


app = FastAPI(title=settings.app_name, lifespan=lifespan)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(SessionRenewMiddleware)        # sliding session: active users stay logged in

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*", "X-CSRF-Token"],
)

app.include_router(auth.router)
app.include_router(filters_api.router)
app.include_router(status_api.router)
app.include_router(logs.router)
app.include_router(settings_api.router)
app.include_router(backup.router)
app.include_router(favorites.router)
app.include_router(vinted_api.router)


@app.get("/api/health")
async def health() -> dict:
    """Unauthenticated - used by the Docker healthcheck."""
    return {"status": "ok"}
