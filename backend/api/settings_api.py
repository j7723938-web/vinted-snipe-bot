from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.deps import get_current_user, require_admin, verify_csrf
from backend.auth.security import encrypt_secret
from backend.schemas import (
    DiscordSettingsRead,
    DiscordSettingsUpdate,
    GeneralSettingsRead,
    GeneralSettingsUpdate,
    TestMessageRequest,
)
from bot.manager import clean_token
from config import get_settings
from config.runtime import get_override, set_override
from database.models import User
from database.session import get_db

router = APIRouter(prefix="/api/settings", tags=["settings"])
settings = get_settings()


@router.get("/discord", response_model=DiscordSettingsRead)
async def get_discord_settings(request: Request, _user: User = Depends(get_current_user)) -> DiscordSettingsRead:
    manager = getattr(request.app.state, "bot_manager", None)
    guild_id = await get_override("discord_guild_id") or settings.discord_guild_id
    default_channel = await get_override("discord_default_channel_id") or settings.discord_default_channel_id
    token_set = bool(await get_override("discord_bot_token") or settings.discord_bot_token)
    webhook_set = bool(await get_override("discord_webhook_url") or settings.discord_webhook_url)
    return DiscordSettingsRead(
        guild_id=guild_id, default_channel_id=default_channel, webhook_url_set=webhook_set, token_set=token_set,
        bot_online=bool(manager and manager.is_online),
        bot_name=manager.bot_name if manager else None,
        bot_error=manager.last_error if manager else None,
    )


@router.put("/discord", response_model=DiscordSettingsRead, dependencies=[Depends(verify_csrf)])
async def update_discord_settings(
    payload: DiscordSettingsUpdate, request: Request, _admin: User = Depends(require_admin)
) -> DiscordSettingsRead:
    if payload.bot_token:
        # Connect first: a wrong token is rejected before anything is saved,
        # and a working connection is never torn down for a typo.
        manager = request.app.state.bot_manager
        token = clean_token(payload.bot_token)
        error = await manager.start(token)
        if error and "ungültig" in error:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, error)
        await set_override("discord_bot_token", encrypt_secret(token), is_secret=True)
    if payload.webhook_url is not None:
        await set_override("discord_webhook_url", encrypt_secret(payload.webhook_url), is_secret=True)
    if payload.guild_id is not None:
        await set_override("discord_guild_id", payload.guild_id)
    if payload.default_channel_id is not None:
        await set_override("discord_default_channel_id", payload.default_channel_id)

    return await get_discord_settings(request, _user=_admin)  # reuse the masking logic above


@router.post("/discord/test")
async def send_test_message(
    payload: TestMessageRequest, request: Request, _admin: User = Depends(require_admin)
) -> dict:
    notifier = getattr(request.app.state, "notification_service", None)
    if notifier is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Discord-Bot ist nicht bereit")
    try:
        message_id = await notifier.send_test_message(payload.channel_id)
    except Exception as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Senden fehlgeschlagen: {exc}") from exc
    return {"ok": True, "message_id": message_id}


@router.get("/general", response_model=GeneralSettingsRead)
async def get_general_settings(_user: User = Depends(get_current_user)) -> GeneralSettingsRead:
    poll_interval = await get_override("poll_interval_seconds")
    language = await get_override("language")
    timezone = await get_override("timezone")
    return GeneralSettingsRead(
        poll_interval_seconds=int(poll_interval) if poll_interval else settings.poll_interval_seconds,
        max_concurrent_searches=settings.max_concurrent_searches,
        language=language or settings.default_locale,
        timezone=timezone or settings.timezone,
    )


@router.put("/general", response_model=GeneralSettingsRead, dependencies=[Depends(verify_csrf)])
async def update_general_settings(
    payload: GeneralSettingsUpdate, _admin: User = Depends(require_admin)
) -> GeneralSettingsRead:
    if payload.poll_interval_seconds is not None:
        await set_override("poll_interval_seconds", str(payload.poll_interval_seconds))
    if payload.language is not None:
        await set_override("language", payload.language)
    if payload.timezone is not None:
        await set_override("timezone", payload.timezone)
    # max_concurrent_searches intentionally not live-updatable here: it sizes
    # an asyncio.Semaphore created once at startup. Change it in .env and
    # restart the backend container - see docs/INSTALLATION.md.

    return await get_general_settings(_user=_admin)
