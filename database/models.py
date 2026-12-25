"""ORM models. Kept in one module since the schema is small and closely related."""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Enum, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database.session import Base


def _utcnow() -> datetime:
    return datetime.utcnow()


class LogLevel(str, enum.Enum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    filters: Mapped[list["SearchFilter"]] = relationship(back_populates="owner", cascade="all, delete-orphan")
    favorites: Mapped[list["FavoriteListing"]] = relationship(back_populates="user", cascade="all, delete-orphan")


class SearchFilter(Base):
    """One independent search configuration. A user may create any number of these."""

    __tablename__ = "search_filters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))

    name: Mapped[str] = mapped_column(String(128))

    # Every list field is stored as JSON. Empty list == "no restriction on this dimension".
    brands: Mapped[list[str]] = mapped_column(JSON, default=list)
    categories: Mapped[list[str]] = mapped_column(JSON, default=list)
    sizes: Mapped[list[str]] = mapped_column(JSON, default=list)
    conditions: Mapped[list[str]] = mapped_column(JSON, default=list)
    colors: Mapped[list[str]] = mapped_column(JSON, default=list)
    materials: Mapped[list[str]] = mapped_column(JSON, default=list)
    keywords: Mapped[list[str]] = mapped_column(JSON, default=list)
    excluded_keywords: Mapped[list[str]] = mapped_column(JSON, default=list)

    price_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_max: Mapped[float | None] = mapped_column(Float, nullable=True)

    country: Mapped[str] = mapped_column(String(8), default="de")
    language: Mapped[str] = mapped_column(String(8), default="de")
    shipping: Mapped[str] = mapped_column(String(32), default="any")  # any | domestic | international
    sort: Mapped[str] = mapped_column(String(32), default="newest_first")

    discord_channel_id: Mapped[str] = mapped_column(String(32), default="")
    # Optional: a pasted Vinted search link. If set, this exact search is monitored.
    source_url: Mapped[str] = mapped_column(String(2048), default="", server_default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    autobuy_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    autobuy_max_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Whose linked Vinted account (Discord user id, via /setup) autobuy uses; that user gets the DM.
    autobuy_discord_user_id: Mapped[str] = mapped_column(String(32), default="", server_default="")
    # Community: Discord user who created this filter with /filter_neu ("" = made in the dashboard).
    discord_owner_id: Mapped[str] = mapped_column(String(32), default="", server_default="")

    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_match_count: Mapped[int] = mapped_column(Integer, default=0)
    total_matches: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    owner: Mapped["User"] = relationship(back_populates="filters")
    notifications: Mapped[list["Notification"]] = relationship(back_populates="search_filter", cascade="all, delete-orphan")


class Listing(Base):
    """A single Vinted item we've seen. Deduplicated on `vinted_item_id`."""

    __tablename__ = "listings"
    __table_args__ = (UniqueConstraint("vinted_item_id", "country", name="uq_listing_item_country"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vinted_item_id: Mapped[str] = mapped_column(String(32), index=True)
    country: Mapped[str] = mapped_column(String(8), default="de")

    title: Mapped[str] = mapped_column(String(512))
    url: Mapped[str] = mapped_column(String(512))
    price_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_currency: Mapped[str] = mapped_column(String(8), default="EUR")
    brand: Mapped[str | None] = mapped_column(String(128), nullable=True)
    size: Mapped[str | None] = mapped_column(String(64), nullable=True)
    condition: Mapped[str | None] = mapped_column(String(64), nullable=True)

    seller_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    seller_login: Mapped[str | None] = mapped_column(String(128), nullable=True)
    seller_rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    seller_reviews_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seller_url: Mapped[str | None] = mapped_column(String(512), nullable=True)

    shipping_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    image_urls: Mapped[list[str]] = mapped_column(JSON, default=list)

    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    notifications: Mapped[list["Notification"]] = relationship(back_populates="listing", cascade="all, delete-orphan")
    favorited_by: Mapped[list["FavoriteListing"]] = relationship(back_populates="listing", cascade="all, delete-orphan")


class Notification(Base):
    """Records that a given listing was matched against a given filter and (attempted to be) sent to Discord."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id", ondelete="CASCADE"))
    filter_id: Mapped[int] = mapped_column(ForeignKey("search_filters.id", ondelete="CASCADE"))
    discord_message_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | sent | failed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    listing: Mapped["Listing"] = relationship(back_populates="notifications")
    search_filter: Mapped["SearchFilter"] = relationship(back_populates="notifications")


class FavoriteListing(Base):
    """A listing a user starred *inside our own dashboard* (no Vinted account involved)."""

    __tablename__ = "favorite_listings"
    __table_args__ = (UniqueConstraint("user_id", "listing_id", name="uq_favorite_user_listing"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    user: Mapped["User"] = relationship(back_populates="favorites")
    listing: Mapped["Listing"] = relationship(back_populates="favorited_by")


class LogEntry(Base):
    __tablename__ = "log_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    level: Mapped[LogLevel] = mapped_column(Enum(LogLevel), default=LogLevel.INFO, index=True)
    module: Mapped[str] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)


class AppSetting(Base):
    """Generic key/value store for settings the dashboard can change at runtime
    (as opposed to deployment-time settings, which stay in `.env`).

    If `is_secret` is True, `value` is stored Fernet-encrypted (see backend/auth/security.py).
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    is_secret: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class PurchaseAttempt(Base):
    """One "prepare checkout" run on the linked Vinted account (button or autobuy).
    The final payment is always confirmed by the user on Vinted itself."""

    __tablename__ = "purchase_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vinted_item_id: Mapped[str] = mapped_column(String(32), index=True)
    listing_id: Mapped[int | None] = mapped_column(ForeignKey("listings.id", ondelete="SET NULL"), nullable=True)
    filter_id: Mapped[int | None] = mapped_column(ForeignKey("search_filters.id", ondelete="SET NULL"), nullable=True)
    mode: Mapped[str] = mapped_column(String(16), default="manual")  # manual | auto
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | ready | failed
    price_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    transaction_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    checkout_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_by: Mapped[str | None] = mapped_column(String(64), nullable=True)  # Discord user id or "autobuy"
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)


class VintedLink(Base):
    """A Vinted account linked by one Discord user via /setup.
    `state_enc` is the Fernet-encrypted session (tokens) - never returned by any API."""

    __tablename__ = "vinted_links"

    discord_user_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    discord_name: Mapped[str] = mapped_column(String(100), default="")
    state_enc: Mapped[str] = mapped_column(Text, default="")
    # {"DE": {"name": .., "address": .., "point_code": .., "point_uuid": .., "rate_uuid": .., "pickup_type": ..}}
    pickup_points: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class ManagedVintedAccount(Base):
    """A Vinted account in the "Vinted Account Manager" (dashboard, any number of accounts).
    Each one has its own isolated session (own cookies/tokens/anon_id - like a separate
    private browser window). `state_enc` is Fernet-encrypted and never returned by any API."""

    __tablename__ = "managed_vinted_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    label: Mapped[str] = mapped_column(String(60), default="")
    color: Mapped[str] = mapped_column(String(16), default="#14a085")
    state_enc: Mapped[str] = mapped_column(Text, default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class DiscordUserSettings(Base):
    """Personal bot settings of one Discord user (community mode, bot/community.py)."""

    __tablename__ = "discord_user_settings"

    discord_user_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    discord_name: Mapped[str] = mapped_column(String(100), default="")
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class BlockedSeller(Base):
    """Gesperrter Verkäufer: seine Artikel werden nicht mehr gemeldet (scraper/seller_blocks.py).

    owner_discord_id = "" -> von einem Admin für ALLE Filter gesperrt;
    sonst nur für die eigenen Filter dieses Discord-Nutzers (sein Kanal / seine Privatnachrichten).
    """

    __tablename__ = "blocked_sellers"
    __table_args__ = (UniqueConstraint("seller_id", "owner_discord_id", name="uq_blocked_seller_owner"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    seller_id: Mapped[str] = mapped_column(String(32), index=True)
    seller_login: Mapped[str] = mapped_column(String(128), default="", server_default="")
    owner_discord_id: Mapped[str] = mapped_column(String(32), default="", server_default="", index=True)
    created_by: Mapped[str] = mapped_column(String(32), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
