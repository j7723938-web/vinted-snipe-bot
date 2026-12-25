"""Pure filter-matching logic.

`FilterMatcher.matches` takes a normalized `ParsedListing` and something
filter-shaped (either the ORM `SearchFilter` or the Pydantic `FilterRead` —
both expose the same attribute names) and returns True/False. No I/O, no
async, no DB session — which is exactly what makes it trivial to unit test.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from filters.schemas import ParsedListing


@runtime_checkable
class FilterLike(Protocol):
    brands: list[str]
    categories: list[str]
    sizes: list[str]
    conditions: list[str]
    colors: list[str]
    materials: list[str]
    keywords: list[str]
    excluded_keywords: list[str]
    price_min: float | None
    price_max: float | None
    shipping: str


def _norm(value: str | None) -> str:
    return (value or "").strip().casefold()


def _any_match(candidate: str | None, allowed: list[str]) -> bool:
    """Empty `allowed` means "no restriction on this dimension" -> always True."""
    if not allowed:
        return True
    if candidate is None:
        return False
    candidate_n = _norm(candidate)
    return any(_norm(item) in candidate_n or candidate_n in _norm(item) for item in allowed)


class FilterMatcher:
    """Stateless matcher — safe to reuse/share across the whole app."""

    @staticmethod
    def matches(listing: ParsedListing, search_filter: FilterLike) -> bool:
        if not _any_match(listing.brand, search_filter.brands):
            return False
        if not _any_match(listing.category, search_filter.categories):
            return False
        if not _any_match(listing.size, search_filter.sizes):
            return False
        if not _any_match(listing.condition, search_filter.conditions):
            return False
        if not _any_match(listing.color, search_filter.colors):
            return False
        if not _any_match(listing.material, search_filter.materials):
            return False

        if search_filter.price_min is not None and (listing.price_amount or 0) < search_filter.price_min:
            return False
        if search_filter.price_max is not None and (listing.price_amount or float("inf")) > search_filter.price_max:
            return False

        haystack = _norm(listing.title) + " " + _norm(listing.description)

        if search_filter.keywords:
            if not any(_norm(kw) in haystack for kw in search_filter.keywords):
                return False

        if search_filter.excluded_keywords:
            if any(_norm(kw) in haystack for kw in search_filter.excluded_keywords):
                return False

        if getattr(search_filter, "shipping", "any") == "domestic" and listing.domestic_shipping is False:
            return False
        if getattr(search_filter, "shipping", "any") == "international" and listing.domestic_shipping is True:
            return False

        return True

    @classmethod
    def find_matching_filters(cls, listing: ParsedListing, search_filters: list[FilterLike]) -> list[FilterLike]:
        return [f for f in search_filters if cls.matches(listing, f)]
