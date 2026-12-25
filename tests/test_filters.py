from datetime import datetime, timezone

import pytest

from filters.matcher import FilterMatcher
from filters.schemas import FilterCreate, ParsedListing


def make_listing(**overrides) -> ParsedListing:
    defaults = dict(
        vinted_item_id="123",
        country="de",
        title="Nike Polo Shirt Dri Fit XS",
        url="https://www.vinted.de/items/123",
        price_amount=45.0,
        price_currency="EUR",
        brand="Nike",
        category="Polo",
        size="XS",
        condition="Neu ohne Etikett",
        color="Schwarz",
        material=None,
        description="",
        seller_rating=4.8,
        seller_reviews_count=654,
        shipping_price=2.95,
        domestic_shipping=True,
        image_urls=["https://example.com/1.jpg"],
        published_at=datetime.now(timezone.utc),
    )
    defaults.update(overrides)
    return ParsedListing(**defaults)


def make_filter(**overrides) -> FilterCreate:
    defaults = dict(name="Test filter")
    defaults.update(overrides)
    return FilterCreate(**defaults)


class TestBrandCategorySizeCondition:
    def test_empty_filter_matches_everything(self):
        assert FilterMatcher.matches(make_listing(), make_filter()) is True

    def test_brand_match_is_case_insensitive(self):
        f = make_filter(brands=["nike", "adidas"])
        assert FilterMatcher.matches(make_listing(brand="Nike"), f) is True

    def test_brand_mismatch_excludes(self):
        f = make_filter(brands=["Adidas", "Lacoste"])
        assert FilterMatcher.matches(make_listing(brand="Nike"), f) is False

    def test_missing_brand_fails_a_brand_filter(self):
        f = make_filter(brands=["Nike"])
        assert FilterMatcher.matches(make_listing(brand=None), f) is False

    def test_size_and_condition_together(self):
        f = make_filter(sizes=["XS", "S"], conditions=["Neu ohne Etikett"])
        assert FilterMatcher.matches(make_listing(size="XS"), f) is True
        assert FilterMatcher.matches(make_listing(size="M"), f) is False


class TestPriceRange:
    def test_price_within_range(self):
        f = make_filter(price_min=20, price_max=50)
        assert FilterMatcher.matches(make_listing(price_amount=45), f) is True

    def test_price_above_max_excludes(self):
        f = make_filter(price_max=40)
        assert FilterMatcher.matches(make_listing(price_amount=45), f) is False

    def test_price_below_min_excludes(self):
        f = make_filter(price_min=50)
        assert FilterMatcher.matches(make_listing(price_amount=45), f) is False

    def test_only_max_set_no_min_restriction(self):
        f = make_filter(price_max=100)
        assert FilterMatcher.matches(make_listing(price_amount=1), f) is True


class TestKeywords:
    def test_keyword_must_appear_in_title(self):
        f = make_filter(keywords=["dri fit"])
        assert FilterMatcher.matches(make_listing(title="Nike Polo Dri Fit XS"), f) is True
        assert FilterMatcher.matches(make_listing(title="Nike Polo Cotton XS"), f) is False

    def test_excluded_keyword_removes_match(self):
        f = make_filter(excluded_keywords=["damaged", "beschädigt"])
        assert FilterMatcher.matches(make_listing(title="Nike Polo - leicht beschädigt"), f) is False
        assert FilterMatcher.matches(make_listing(title="Nike Polo - neuwertig"), f) is True

    def test_excluded_keyword_beats_keyword_match(self):
        f = make_filter(keywords=["polo"], excluded_keywords=["beschädigt"])
        assert FilterMatcher.matches(make_listing(title="Polo - beschädigt"), f) is False


class TestShipping:
    def test_domestic_only_excludes_international(self):
        f = make_filter(shipping="domestic")
        assert FilterMatcher.matches(make_listing(domestic_shipping=False), f) is False
        assert FilterMatcher.matches(make_listing(domestic_shipping=True), f) is True

    def test_unknown_shipping_is_not_excluded(self):
        """If Vinted didn't tell us domestic/international, don't over-filter."""
        f = make_filter(shipping="domestic")
        assert FilterMatcher.matches(make_listing(domestic_shipping=None), f) is True


class TestFindMatchingFilters:
    def test_listing_can_match_multiple_filters(self):
        f1 = make_filter(name="a", brands=["Nike"])
        f2 = make_filter(name="b", price_max=100)
        f3 = make_filter(name="c", brands=["Adidas"])
        matches = FilterMatcher.find_matching_filters(make_listing(), [f1, f2, f3])
        assert {f.name for f in matches} == {"a", "b"}


@pytest.mark.parametrize("price", [None])
def test_no_price_data_does_not_crash_with_price_filter(price):
    f = make_filter(price_max=50)
    listing = make_listing(price_amount=price)
    # Missing price data should fail a price_max check rather than raise.
    assert FilterMatcher.matches(listing, f) is False

