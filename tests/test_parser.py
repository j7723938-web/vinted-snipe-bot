from scraper.parser import parse_item, parse_items


def test_parses_a_well_formed_item():
    raw = {
        "id": 4242424242,
        "title": "Polo manche courte dri fit XS",
        "url": "https://www.vinted.fr/items/4242424242-polo",
        "price": {"amount": "45.00", "currency_code": "EUR"},
        "brand_title": "Nike",
        "size_title": "XS",
        "status": "Neu ohne Etiketten",
        "photos": [{"url": "https://img.example.com/1.jpg"}, {"url": "https://img.example.com/2.jpg"}],
        "created_at_ts": 1_752_000_000,
        "user": {"id": 999, "login": "verkaeufer_b", "feedback_reputation": 4.8, "feedback_count": 654},
    }
    listing = parse_item(raw, country="fr")

    assert listing is not None
    assert listing.vinted_item_id == "4242424242"
    assert listing.price_amount == 45.0
    assert listing.price_currency == "EUR"
    assert listing.brand == "Nike"
    assert listing.size == "XS"
    assert listing.seller_login == "verkaeufer_b"
    assert listing.seller_rating == 4.8
    assert listing.seller_reviews_count == 654
    assert len(listing.image_urls) == 2
    assert listing.published_at is not None


def test_handles_plain_string_price_legacy_shape():
    raw = {"id": 1, "title": "T-Shirt", "url": "https://vinted.de/items/1", "price": "19.99"}
    listing = parse_item(raw, country="de")
    assert listing is not None
    assert listing.price_amount == 19.99
    assert listing.price_currency == "EUR"


def test_missing_id_returns_none_instead_of_raising():
    assert parse_item({"title": "no id here"}, country="de") is None


def test_missing_user_does_not_raise():
    raw = {"id": 2, "title": "No seller info", "url": "https://vinted.de/items/2"}
    listing = parse_item(raw, country="de")
    assert listing is not None
    assert listing.seller_login is None
    assert listing.seller_rating is None


def test_single_photo_fallback_when_no_photos_list():
    raw = {"id": 3, "title": "X", "url": "https://vinted.de/items/3", "photo": {"url": "https://img.example.com/x.jpg"}}
    listing = parse_item(raw, country="de")
    assert listing.image_urls == ["https://img.example.com/x.jpg"]


def test_parse_items_skips_broken_entries_but_keeps_good_ones():
    raw_items = [
        {"id": 1, "title": "Good one", "url": "https://vinted.de/items/1"},
        {"title": "Missing id, should be skipped"},
        {"id": 3, "title": "Also good", "url": "https://vinted.de/items/3"},
    ]
    parsed = parse_items(raw_items, country="de")
    assert [p.vinted_item_id for p in parsed] == ["1", "3"]


def test_parses_svc_catalogue_shape():
    raw = {
        "id": 1234567890, "title": "Nike mercurial", "url": "https://www.vinted.de/items/1234567890-nike",
        "price": {"amount": "230.00", "currency_code": "EUR"},
        "service_fee": {"amount": "12.20", "currency_code": "EUR"},
        "total_item_price": {"amount": "242.20", "currency_code": "EUR"},
        "item_box": {"first_line": "Nike", "second_line": "46 · Neu, mit Etikett",
                     "accessibility_label": "Nike mercurial, Marke: Nike, Zustand: Neu, mit Etikett, Größe: 46"},
        "user": {"business": False, "id": 12345678, "login": "verkaeufer_a"},
        "photo": {"url": "https://img/1.webp"},
    }
    listing = parse_item(raw, country="de")
    assert listing.brand == "Nike"
    assert listing.size == "46"
    assert listing.condition == "Neu, mit Etikett"
    assert listing.price_amount == 230.0
    assert listing.service_fee == 12.2
    assert listing.total_price == 242.2
    assert listing.seller_id == "12345678"
    assert listing.seller_login == "verkaeufer_a"
    assert listing.seller_url == "https://www.vinted.de/member/12345678"


def test_item_box_with_only_condition_or_only_size():
    base = {"id": 9, "title": "Lampe", "url": "u", "price": {"amount": "8", "currency_code": "EUR"}}
    cond = parse_item({**base, "item_box": {"first_line": "IKEA", "second_line": "Neu, mit Etikett",
                       "accessibility_label": "Lampe, Marke: IKEA, Zustand: Neu, mit Etikett, 8.00 €"}}, country="de")
    assert cond.condition == "Neu, mit Etikett" and cond.size is None
    size = parse_item({**base, "item_box": {"first_line": "Zara", "second_line": "XL",
                       "accessibility_label": "Hemd, Marke: Zara, Größe: XL, 8.00 €"}}, country="de")
    assert size.size == "XL" and size.condition is None


def test_brand_from_box_title_is_not_brand():
    """24.11.: ohne Marke schreibt Vinted den Titel in item_box.first_line."""
    from scraper.parser import brand_from_box

    assert brand_from_box({"first_line": "Vintage Fleecepullover Gr M", "accessibility_label": "Vintage Fleecepullover "
                           "Gr M, zustand: Gut, größe: M, 10,00 €"}, "Vintage Fleecepullover Gr M") is None
    assert brand_from_box({"first_line": "Polo Ralph Lauren", "accessibility_label": "Polo Ralph Lauren, Marke: Polo "
                           "Ralph Lauren, Zustand: Gut"}, "Polo Ralph Lauren") == "Polo Ralph Lauren"
    assert brand_from_box({"first_line": "Lacoste", "accessibility_label": ""}, "Polo bleu") == "Lacoste"
