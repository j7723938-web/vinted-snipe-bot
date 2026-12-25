import json

from scraper.buyer import find_pickup_points, summarize_checkout, _skeleton
from scraper.vinted_client import extract_seller_details


def test_finds_pickup_points_with_inherited_rate():
    payload = {"checkout": {"id": 1, "components": {"shipping": {
        "rate_uuid": "r-1", "pickup_type": 2, "carrier": {"name": "GLS"},
        "points": [
            {"code": "P2", "name": "Kiosk B", "address": {"street": "Hauptstr. 2", "postal_code": "13469", "city": "Berlin"}, "distance": 900},
            {"code": "P1", "name": "Pin Depot", "address": {"street": "Düsterhauptstr.", "postal_code": "13469", "city": "Berlin"}, "distance": 300},
        ]}}}}
    points = find_pickup_points(payload)
    assert [p["point_code"] for p in points] == ["P1", "P2"]  # nearest first
    assert points[0]["rate_uuid"] == "r-1" and points[0]["pickup_type"] == 2 and points[0]["carrier"] == "GLS"
    assert points[0]["label"] == "Pin Depot, Düsterhauptstr., 13469 Berlin"


def test_no_false_pickup_points():
    assert find_pickup_points({"item": {"id": 1, "title": "x", "code": "A"}}) == []


def test_summary_total():
    s = summarize_checkout({"checkout": {"total_price": {"amount": "13.79", "currency_code": "EUR"}}})
    assert s["total"] == "13.79 EUR"


def test_skeleton_has_no_values():
    sk = _skeleton({"name": "Max Mustermann", "list": [{"street": "Geheim 1"}]})
    assert "Mustermann" not in json.dumps(sk) and "Geheim" not in json.dumps(sk)


def test_seller_details_from_profile():
    user = {"id": 5, "login": "verkaeufer_a", "country_iso_code": "IT", "feedback_reputation": 0.9,
            "feedback_count": 94, "photo": {"url": "https://img/a.jpg"}}
    payload = '5:["$","div",null,%s]' % json.dumps({"user": user})
    html = "<script>self.__next_f.push([1,%s])</script>" % json.dumps(payload)
    d = extract_seller_details(html, 5)
    assert d["seller_country"] == "IT" and d["seller_rating"] == 4.5 and d["seller_photo_url"] == "https://img/a.jpg"
