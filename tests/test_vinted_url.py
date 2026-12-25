import pytest

from filters.vinted_url import country_from_url, normalize_vinted_url


def test_normalizes_and_keeps_query():
    url = normalize_vinted_url("vinted.de/catalog?search_text=nike&brand_ids[]=53#x")
    assert url == "https://www.vinted.de/catalog?search_text=nike&brand_ids[]=53"
    assert country_from_url(url) == "de"


def test_country_from_other_domains():
    assert country_from_url(normalize_vinted_url("https://www.vinted.fr/catalog?search_text=a")) == "fr"
    assert country_from_url(normalize_vinted_url("https://www.vinted.co.uk/catalog")) == "gb"


@pytest.mark.parametrize("bad", ["https://example.com/catalog", "https://www.vinted.de/items/123-x"])
def test_rejects_non_catalog_or_foreign(bad):
    with pytest.raises(ValueError):
        normalize_vinted_url(bad)


def test_empty_is_allowed():
    assert normalize_vinted_url("  ") == ""


def test_link_pasted_twice_and_duplicate_params_are_cleaned():
    from filters.vinted_url import normalize_vinted_url
    from scraper.vinted_client import build_api_params, catalog_params_from_url

    once = ("https://www.vinted.de/catalog?search_text=levis%20herren%20501&price_to=15.00&currency=EUR"
            "&search_id=32654224092&order=newest_first")
    url = normalize_vinted_url(once + once)
    assert url.count("http") == 1 and "search_id" not in url and url.count("price_to") == 1
    plain, attrs = catalog_params_from_url(url)
    params = build_api_params(plain=plain, attributes=attrs, currency="EUR")
    assert [k for k, _ in params].count("price_to") == 1
    brands = normalize_vinted_url("https://www.vinted.de/catalog?brand_ids[]=53&brand_ids[]=14&brand_ids[]=53")
    assert catalog_params_from_url(brands)[1] == {"brand": ["53", "14"]}
