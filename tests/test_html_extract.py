import json

from scraper.vinted_client import build_api_params, catalog_params_from_url, extract_items_from_html

PRODUCT = {
    "id": 123,
    "productItem": {
        "id": 123, "title": "Nike Pulli", "url": "/items/123-nike-pulli",
        "price": {"amount": "12.00", "currencyCode": "EUR"},
        "totalItemPrice": {"amount": "13.30", "currencyCode": "EUR"},
        "thumbnailUrl": "https://img/t.webp", "photos": [{"url": "https://img/f800.webp", "isMain": True}],
        "user": {"id": 77, "photo": None},
        "itemBox": {"firstLine": "Nike", "secondLine": "M · Sehr gut",
                    "accessibilityLabel": "Nike Pulli, Marke: Nike, Zustand: Sehr gut, Größe: M, 12.00 €"},
    },
}
# Category trees also contain id/title/url objects - these must not become "listings".
CATEGORY = {"id": 1904, "title": "Damen", "url": "/catalog/1904-women", "catalogs": []}


def _next_page(payload_obj):
    payload = '5:["$","div",null,%s]' % json.dumps(payload_obj, separators=(",", ":"))
    return "<script>self.__next_f.push([1,%s])</script>" % json.dumps(payload)


def test_extracts_product_items_and_ignores_categories():
    html = _next_page({"catalogTree": [CATEGORY], "items": {"items": [PRODUCT, {**PRODUCT, "id": 124,
                       "productItem": {**PRODUCT["productItem"], "id": 124, "url": "/items/124-x"}}]}})
    items, chunks = extract_items_from_html(html)
    assert chunks == 1
    assert [i["id"] for i in items] == [123, 124]
    first = items[0]
    assert first["price"] == {"amount": "12.00", "currency_code": "EUR"}
    assert first["item_box"]["second_line"] == "M · Sehr gut"
    assert first["user"]["id"] == 77


def test_category_tree_alone_gives_no_items():
    items, _ = extract_items_from_html(_next_page({"catalogTree": [CATEGORY]}))
    assert items == []


def test_url_filters_are_converted_to_attribute_ids():
    plain, attrs = catalog_params_from_url(
        "https://www.vinted.de/catalog?search_text=jordan&brand_ids[]=53&brand_ids[]=14"
        "&size_ids[]=208&catalog[]=1231&price_to=40&order=relevance&page=3"
    )
    assert ("search_text", "jordan") in plain and ("price_to", "40") in plain
    assert attrs == {"brand": ["53", "14"], "size": ["208"], "catalog": ["1231"]}
    params = build_api_params(plain=plain, attributes=attrs, currency="EUR")
    assert ("attribute_ids[brand]", "53,14") in params
    assert ("order", "newest_first") in params
    assert ("order", "relevance") not in params


def test_catalog_path_id_becomes_catalog_filter():
    _, attrs = catalog_params_from_url("https://www.vinted.de/catalog/1231-men-shoes?brand_ids[]=53")
    assert attrs["catalog"] == ["1231"]


def test_item_page_details_and_upload_age():
    from scraper.vinted_client import extract_item_details, parse_upload_age_seconds

    plugins = [
        {"name": "description", "type": "description", "data": {"description": "Zeile 1\nZeile 2"}},
        {"name": "attributes", "type": "attributes", "data": {"attributes": [
            {"code": "upload_date", "data": {"title": "Hochgeladen", "value": "4 Min."}, "type": "text"}]}},
        {"name": "buy", "type": "buy", "data": {"item_id": "1", "seller_id": "14604564"}},
        {"name": "make_offer", "type": "make_offer", "data": {"photos": [{"url": "a"}, {"url": "b"}, {"url": "c"}]}},
        {"name": "user_info_header", "type": "user_info_header",
         "data": {"feedback_reputation": 0.9, "feedback_count": 256, "name": "mag-234"}},
    ]
    html = _next_page({"plugins": plugins})
    d = extract_item_details(html)
    assert d["description"] == "Zeile 1\nZeile 2"
    assert d["upload_age_seconds"] == 240
    assert d["seller_rating"] == 4.5 and d["seller_reviews_count"] == 256
    assert d["seller_id"] == "14604564"
    assert d["image_urls"] == ["a", "b", "c"]
    assert parse_upload_age_seconds("Gerade eben") == 0
    assert parse_upload_age_seconds("vor 2 Stunden") == 7200
    assert parse_upload_age_seconds("3 days ago") == 3 * 86400


def test_short_description_three_lines():
    from bot.embeds import short_description

    assert short_description("a\n\nb\nc\nd") == "a\nb\nc **[…]**"
    assert short_description("") == ""
