from __future__ import annotations

from datetime import date

from app.config import Settings
from app.models import Product
from app.research import rank_products, score_product

RUN_DATE = date(2026, 12, 6)


def make_product(**overrides) -> Product:
    payload = {
        "external_id": "p1",
        "title": "Steel Water Bottle 1 Litre",
        "url": "https://www.meesho.com/p1",
        "affiliate_url": "https://www.meesho.com/p1?aff=abc",
        "image_urls": ["https://cdn.example.com/1.jpg"],
        "price": 349,
        "rating": 4.2,
        "review_count": 400,
        "category": "home-kitchen",
        "tags": ["bottle", "hydration"],
    }
    payload.update(overrides)
    return Product(**payload)


def test_unknown_signals_are_not_invented():
    settings = Settings()
    candidate = score_product(
        make_product(),
        "morning",
        run_date=RUN_DATE,
        category_usage={},
        settings=settings,
        live=False,
    )
    assert candidate.product.demand_score is None
    assert candidate.product.trend_score is None
    assert "demand signal unknown" in candidate.warnings
    assert "trend signal unknown" in candidate.warnings


def test_unknown_rating_is_a_blocker():
    settings = Settings()
    candidate = score_product(
        make_product(rating=None),
        "morning",
        run_date=RUN_DATE,
        category_usage={},
        settings=settings,
        live=False,
    )
    assert not candidate.eligible
    assert "rating unknown" in candidate.blockers


def test_low_rating_is_a_blocker():
    candidate = score_product(
        make_product(rating=2.5),
        "morning",
        run_date=RUN_DATE,
        category_usage={},
        settings=Settings(),
        live=False,
    )
    assert any("rating below" in blocker for blocker in candidate.blockers)


def test_sample_data_blocked_when_live():
    settings = Settings()
    dry = score_product(
        make_product(is_sample=True),
        "morning",
        run_date=RUN_DATE,
        category_usage={},
        settings=settings,
        live=False,
    )
    live = score_product(
        make_product(is_sample=True),
        "morning",
        run_date=RUN_DATE,
        category_usage={},
        settings=settings,
        live=True,
    )
    assert dry.eligible
    assert not live.eligible
    assert "sample data cannot be published live" in live.blockers


def test_affiliate_link_on_other_domain_is_blocked():
    candidate = score_product(
        make_product(affiliate_url="https://shady-shop.test/p1?aff=abc"),
        "morning",
        run_date=RUN_DATE,
        category_usage={},
        settings=Settings(),
        live=False,
    )
    assert any("domain" in blocker.lower() for blocker in candidate.blockers)


def test_slot_fit_changes_between_morning_and_evening():
    product = make_product(tags=["lamp", "evening-routine"], category="home-decor")
    morning = score_product(
        product,
        "morning",
        run_date=RUN_DATE,
        category_usage={},
        settings=Settings(),
        live=False,
    )
    evening = score_product(
        product,
        "evening",
        run_date=RUN_DATE,
        category_usage={},
        settings=Settings(),
        live=False,
    )
    assert evening.components["slot"] > morning.components["slot"]


def test_category_diversity_penalises_repeats():
    product = make_product()
    fresh = score_product(
        product,
        "morning",
        run_date=RUN_DATE,
        category_usage={},
        settings=Settings(),
        live=False,
    )
    used = score_product(
        product,
        "morning",
        run_date=RUN_DATE,
        category_usage={"home-kitchen": 2},
        settings=Settings(),
        live=False,
    )
    assert used.score < fresh.score


def test_ranking_is_deterministic_for_same_day():
    settings = Settings()
    products = [make_product(external_id=f"p{i}", title=f"Bottle {i}") for i in range(3)]
    first = rank_products(
        products,
        "morning",
        run_date=RUN_DATE,
        category_usage={},
        settings=settings,
        live=False,
    ).candidates
    second = rank_products(
        products,
        "morning",
        run_date=RUN_DATE,
        category_usage={},
        settings=settings,
        live=False,
    ).candidates
    assert [candidate.product.external_id for candidate in first] == [
        candidate.product.external_id for candidate in second
    ]


def test_rank_products_reports_rejections():
    settings = Settings()
    products = [
        make_product(external_id="ok"),
        make_product(external_id="bad", rating=None),
    ]
    result = rank_products(
        products,
        "morning",
        run_date=RUN_DATE,
        category_usage={},
        settings=settings,
        live=False,
    )
    assert len(result.candidates) == 1
    assert sum(result.rejections.values()) == 1
    assert "rating unknown" in result.rejection_summary()


def test_high_min_score_rejects_everything():
    settings = Settings(min_product_score=99.9)
    result = rank_products(
        [make_product()],
        "morning",
        run_date=RUN_DATE,
        category_usage={},
        settings=settings,
        live=False,
    )
    assert not result.candidates
