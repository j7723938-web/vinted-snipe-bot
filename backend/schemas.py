from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class LoginRequest(BaseModel):
    username: str
    password: str


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    is_admin: bool
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None = None


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=72)
    is_admin: bool = False


class StatusResponse(BaseModel):
    bot_online: bool
    bot_uptime_seconds: float
    backend_uptime_seconds: float
    cpu_percent: float
    ram_percent: float
    ram_used_mb: float
    ram_total_mb: float
    temperature_celsius: float | None
    listings_found_total: int
    notifications_sent_total: int
    active_filter_count: int
    active_poll_tasks: int


class LogEntryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    level: str
    module: str
    message: str
    created_at: datetime


class DiscordSettingsRead(BaseModel):
    guild_id: str
    default_channel_id: str
    webhook_url_set: bool
    token_set: bool
    bot_online: bool = False
    bot_name: str | None = None
    bot_error: str | None = None


class DiscordSettingsUpdate(BaseModel):
    bot_token: str | None = None
    guild_id: str | None = None
    default_channel_id: str | None = None
    webhook_url: str | None = None


class GeneralSettingsRead(BaseModel):
    poll_interval_seconds: int
    max_concurrent_searches: int
    language: str
    timezone: str


class GeneralSettingsUpdate(BaseModel):
    poll_interval_seconds: int | None = Field(default=None, ge=1)
    max_concurrent_searches: int | None = Field(default=None, ge=1, le=20)
    language: str | None = None
    timezone: str | None = None


class TestMessageRequest(BaseModel):
    channel_id: str


class FavoriteListingRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    url: str
    price_amount: float | None
    price_currency: str
    brand: str | None
    image_urls: list[str]
    created_at: datetime
