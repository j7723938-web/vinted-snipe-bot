"""
Central application configuration.

Everything here is sourced from environment variables (via a `.env` file in
development, or real environment variables in Docker/systemd). Nothing
sensitive is hardcoded. See `.env.example` for the full list of supported
variables and sane defaults.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Typed, validated application settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- General -----------------------------------------------------
    app_name: str = "Vinted Monitor"
    environment: str = Field(default="production", description="production | development")
    log_level: str = Field(default="INFO")
    timezone: str = Field(default="Europe/Berlin")
    default_locale: str = Field(default="de", description="de | en, used for Discord embed labels")

    # --- Database ------------------------------------------------------
    # Default: local SQLite file (zero-config, perfect for a single Raspberry Pi).
    # Optionally point this at Postgres, e.g.:
    #   postgresql+asyncpg://user:pass@postgres:5432/vinted_monitor
    database_url: str = Field(default=f"sqlite+aiosqlite:///{BASE_DIR}/data/app.db")

    # --- Security --------------------------------------------------------
    jwt_secret: str = Field(
        default="CHANGE_ME_INSECURE_DEFAULT",
        description="Used to sign JWT access/refresh tokens. MUST be overridden in production.",
    )
    jwt_algorithm: str = Field(default="HS256")
    # Sliding session (backend/auth/session.py): the login lasts this long counted from the LAST renewal, and an active
    # user is renewed automatically. 14 days without use. (Was a fixed 30 minutes without renewal - users got logged out.)
    access_token_expire_minutes: int = Field(default=14 * 24 * 60)
    session_renew_after_seconds: int = Field(default=3600)
    refresh_token_expire_days: int = Field(default=14)
    config_encryption_key: str = Field(
        default="",
        description=(
            "Fernet key (32 url-safe base64 bytes) used to encrypt sensitive config "
            "values (e.g. Discord token) at rest in the database. Generate with "
            "`python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\"`."
        ),
    )
    # Plain string on purpose, not list[str]: pydantic-settings tries to
    # JSON-decode env values for list-typed fields *before* any custom
    # validator runs, which crashes on a plain comma-separated string like
    # "http://a,http://b". Splitting it ourselves in `cors_origins_list`
    # sidesteps that entirely.
    cors_origins: str = Field(default="http://localhost:5173,http://localhost:8080")

    # Off by default: this project is meant to run over plain HTTP on a home
    # LAN (no domain/TLS cert). A `Secure` cookie is only ever stored by the
    # browser over HTTPS - leaving this off is what lets login work at all
    # for the common "http://<pi-ip>:8080" setup. Flip to true only if you
    # put a real HTTPS reverse proxy in front of this.
    cookie_secure: bool = Field(default=False)

    # --- Discord -----------------------------------------------------------
    discord_bot_token: str = Field(default="")
    discord_guild_id: str = Field(default="")
    discord_default_channel_id: str = Field(default="")
    discord_webhook_url: str = Field(default="", description="Optional fallback if no bot token is set")

    # --- Scraper / polling ------------------------------------------------
    poll_interval_seconds: int = Field(default=30, ge=1, description="Minimum seconds between polls of the same filter")
    poll_jitter_seconds: int = Field(default=8, ge=0, description="Random +/- jitter added to each poll to look less robotic")
    max_concurrent_searches: int = Field(default=4, ge=1, le=20)
    http_timeout_seconds: int = Field(default=15)
    use_playwright_fallback: bool = Field(
        default=False,
        description="Only enable if the plain aiohttp client starts failing consistently. Heavier on RAM/CPU.",
    )
    vinted_csrf_token: str = Field(default="", description="Override for Vinted's web X-CSRF-Token constant (normally not needed)")
    seen_listings_cache_size: int = Field(default=5000, description="In-memory LRU size for duplicate-detection")

    # --- Rate limiting -----------------------------------------------------
    rate_limit_login: str = Field(default="5/minute")
    rate_limit_api: str = Field(default="120/minute")

    @property
    def cors_origins_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def is_development(self) -> bool:
        return self.environment.lower().startswith("dev")


@lru_cache
def get_settings() -> Settings:
    """Cached settings accessor — safe to call from anywhere (sync or async)."""
    return Settings()
