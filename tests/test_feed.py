from __future__ import annotations

import json

import pytest

from app.config import Settings
from app.feed import FeedError, load_feed, parse_csv_text, parse_json_payload

GOOD = {
    "external_id": "p1",
    "title": "Steel Water Bottle 1 Litre",
    "url": "https://www.meesho.com/p1",
    "affiliate_url": "https://www.meesho.com/p1?aff=abc",
    "image_urls": ["https://cdn.example.com/1.jpg"],
    "price": 349,
    "rating": 4.2,
    "review_count": 120,
}


def test_json_payload_accepts_list_and_dict():
    rows, rejected = parse_json_payload(
        [GOOD], default_source="test", default_sample=False
    )
    assert len(rows) == 1 and not rejected
    rows, rejected = parse_json_payload(
        {"products": [GOOD]}, default_source="test", default_sample=False
    )
    assert len(rows) == 1 and not rejected
    rows, rejected = parse_json_payload(
        {"items": [GOOD]}, default_source="test", default_sample=False
    )
    assert len(rows) == 1 and not rejected


def test_json_payload_keeps_bad_rows_out():
    bad = dict(GOOD, external_id="", price="free")
    rows, rejected = parse_json_payload(
        [GOOD, bad], default_source="test", default_sample=False
    )
    assert len(rows) == 1
    assert rejected


def test_sample_flag_propagates():
    rows, _ = parse_json_payload([GOOD], default_source="s", default_sample=True)
    assert rows[0]["is_sample"] is True


def test_csv_parsing_with_aliases():
    text = (
        "id,name,product_url,affiliate_link,image_url,price,rating,reviews,category\n"
        "p2,Study Table,https://www.meesho.com/p2,https://www.meesho.com/p2?aff=1,"
        "https://cdn.example.com/2.jpg,899,4,50,home-work\n"
    )
    rows, rejected = parse_csv_text(text, default_source="csv", default_sample=False)
    assert not rejected
    assert rows[0]["external_id"] == "p2"
    assert rows[0]["title"] == "Study Table"
    assert rows[0]["review_count"] == 50


def test_csv_missing_affiliate_link_is_rejected():
    text = "id,name,url,price,image_url\np3,Table,https://www.meesho.com/p3,899,https://x.test/a.jpg\n"
    rows, rejected = parse_csv_text(text, default_source="csv", default_sample=False)
    assert not rows
    assert rejected


def test_feed_without_configuration_raises():
    settings = Settings(product_feed_url="", product_feed_file="")
    with pytest.raises(FeedError):
        load_feed(settings)


def test_local_file_feed_and_sample_marking(tmp_path):
    payload = {"products": [GOOD]}
    path = tmp_path / "sample_products.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    settings = Settings(product_feed_url="", product_feed_file=str(path))
    feed = load_feed(settings)
    assert len(feed.products) == 1
    assert feed.products[0].is_sample is True


def test_missing_file_rejected(tmp_path):
    settings = Settings(product_feed_url="", product_feed_file=str(tmp_path / "nope.json"))
    with pytest.raises(FeedError):
        load_feed(settings)


def test_price_parsing_with_currency_symbols():
    text = (
        "id,title,url,affiliate_url,image_urls,price\n"
        "p4,Test,https://www.meesho.com/p4,https://www.meesho.com/p4?aff=1,"
        "https://x.test/a.jpg,\"Rs. 1,299\"\n"
    )
    rows, rejected = parse_csv_text(text, default_source="csv", default_sample=False)
    assert not rejected
    assert rows[0]["price"] == 1299.0
