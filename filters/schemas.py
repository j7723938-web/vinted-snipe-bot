"""Pydantic schemas for filters (API in/out) and the normalized listing shape
used between the scraper and the filter engine. Kept independent from the
SQLAlchemy models so `FilterMatcher` can be unit-tested with zero DB/async setup.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from filters.vinted_url import normalize_vinted_url

VALID_SHIPPING = {"any", "domestic", "international"}
VALID_SORT = {"newest_first", "price_low_to_high", "price_high_to_low", "relevance"}


class FilterBase(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    brands: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    sizes: list[str] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)
    colors: list[str] = Field(default_factory=list)
    materials: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    excluded_keywords: list[str] = Field(default_factory=list)
    price_min: float | None = Field(default=None, ge=0)
    price_max: float | None = Field(default=None, ge=0)
    country: str = Field(default="de", min_length=2, max_length=8)
    language: str = Field(default="de", min_length=2, max_length=8)
    shipping: str = Field(default="any")
    sort: str = Field(default="newest_first")
    discord_channel_id: str = Field(default="")
    source_url: str = Field(default="", max_length=2048)
    is_active: bool = Field(default=True)
    # Autobuy: bei einem neuen Treffer bis max. diesem Gesamtpreis (inkl.
    # Käuferschutz) wird automatisch die Vinted-Kasse vorbereitet.
    autobuy_enabled: bool = Field(default=False)
    autobuy_max_price: float | None = Field(default=None, ge=0)
    autobuy_discord_user_id: str = Field(default="", max_length=32)

    @field_validator("source_url")
    @classmethod
    def _valid_source_url(cls, v: str) -> str:
        return normalize_vinted_url(v)

    @field_validator("shipping")
    @classmethod
    def _valid_shipping(cls, v: str) -> str:
        if v not in VALID_SHIPPING:
            raise ValueError(f"shipping must be one of {VALID_SHIPPING}")
        return v

    @field_validator("sort")
    @classmethod
    def _valid_sort(cls, v: str) -> str:
        if v not in VALID_SORT:
            raise ValueError(f"sort must be one of {VALID_SORT}")
        return v

    @field_validator(
        "brands", "categories", "sizes", "conditions", "colors", "materials", "keywords", "excluded_keywords",
        mode="before",
    )
    @classmethod
    def _normalize_list(cls, v: object) -> object:
        if v is None:
            return []
        if isinstance(v, str):
            return [v]
        return v


class FilterCreate(FilterBase):
    pass


class FilterUpdate(BaseModel):
    """All fields optional — a PATCH-style partial update."""

    name: str | None = None
    brands: list[str] | None = None
    categories: list[str] | None = None
    sizes: list[str] | None = None
    conditions: list[str] | None = None
    colors: list[str] | None = None
    materials: list[str] | None = None
    keywords: list[str] | None = None
    excluded_keywords: list[str] | None = None
    price_min: float | None = None
    price_max: float | None = None
    country: str | None = None
    language: str | None = None
    shipping: str | None = None
    sort: str | None = None
    discord_channel_id: str | None = None
    source_url: str | None = None
    is_active: bool | None = None
    autobuy_enabled: bool | None = None
    autobuy_max_price: float | None = None
    autobuy_discord_user_id: str | None = None

    @field_validator("source_url")
    @classmethod
    def _valid_source_url(cls, v: str | None) -> str | None:
        return None if v is None else normalize_vinted_url(v)


class FilterRead(FilterBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    owner_id: int
    created_at: datetime
    updated_at: datetime
    last_polled_at: datetime | None = None
    last_match_count: int = 0
    total_matches: int = 0
    last_error: str | None = None


class ParsedListing(BaseModel):
    """Normalized shape of a single Vinted item, independent of the raw API response.

    This is what `scraper.parser` produces and what `FilterMatcher` consumes —
    the seam between "talking to Vinted" and "deciding if we care".
    """

    vinted_item_id: str
    country: str
    title: str
    url: str
    price_amount: float | None = None
    price_currency: str = "EUR"
    service_fee: float | None = None  # Käuferschutz-Gebühr
    total_price: float | None = None  # Preis + Käuferschutz (ohne Versand)
    brand: str | None = None
    category: str | None = None
    size: str | None = None
    condition: str | None = None
    color: str | None = None
    material: str | None = None
    description: str = ""

    seller_id: str | None = None
    seller_login: str | None = None
    seller_rating: float | None = None
    seller_reviews_count: int | None = None
    seller_url: str | None = None

    shipping_price: float | None = None
    domestic_shipping: bool | None = None
    image_urls: list[str] = Field(default_factory=list)
    all_image_urls: list[str] = Field(default_factory=list)  # alle Fotos der Artikelseite (Fake-Check), image_urls max. 4
    seller_country: str | None = None  # ISO code, e.g. "IT" (from the seller profile)
    seller_photo_url: str | None = None
    published_at: datetime | None = None
    insight_note: str | None = None  # optional extra line in the alert footer
    found_early: bool = False  # vom Verkäufer-Radar gefunden, bevor Vinteds Suche ihn zeigt
