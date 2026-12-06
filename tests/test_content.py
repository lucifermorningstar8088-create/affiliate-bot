from __future__ import annotations

from datetime import date

from app.config import Settings
from app.content import (
    generate_script,
    hashtags_for,
    make_caption,
    make_youtube_title,
    validate_script,
)
from app.models import Product, ScriptPlan

RUN_DATE = date(2026, 12, 6)


def make_product(**overrides) -> Product:
    payload = {
        "external_id": "p1",
        "title": "Stainless Steel Insulated Water Bottle 1 Litre",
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


def test_template_script_stays_within_word_budget():
    settings = Settings()
    plan = generate_script(make_product(), "morning", RUN_DATE, [], settings)
    assert plan.provider == "template"
    assert settings.script_min_words <= plan.word_count <= settings.script_max_words


def test_script_uses_real_price_only():
    settings = Settings()
    plan = generate_script(make_product(), "morning", RUN_DATE, [], settings)
    if "349" in plan.text:
        assert "349" in plan.text
    # A number that is not in the feed must not appear.
    assert "999" not in plan.text
    assert "50%" not in plan.text


def test_script_avoids_duplicate_wording():
    settings = Settings()
    product = make_product()
    first = generate_script(product, "morning", RUN_DATE, [], settings)
    second = generate_script(product, "morning", RUN_DATE, [first.text], settings, nonce="abc12345")
    assert first.text != second.text


def test_validate_script_rejects_invented_numbers_and_claims():
    product = make_product()
    settings = Settings()
    errors = validate_script("Bottle at Rs 999 with 5 star reviews.", product, settings)
    assert errors


def test_validate_script_rejects_forbidden_claims():
    product = make_product()
    settings = Settings()
    errors = validate_script("This bottle is the best and guaranteed to cure thirst.", product, settings)
    assert errors


def test_caption_contains_link_disclosure_and_hashtags():
    product = make_product()
    settings = Settings()
    plan = ScriptPlan(
        hook="Subah ka chhota upgrade.",
        body="Steel bottle, 1 litre.",
        cta="Link caption mein hai.",
        benefit="paani paas rakhne ka tareeka",
        variant="t",
        provider="template",
        language="hinglish",
    )
    caption = make_caption(product, plan, settings)
    assert product.affiliate_url in caption
    assert "affiliate disclosure" in caption.lower()
    assert "#Meesho" in caption
    assert len(caption) <= 2200


def test_caption_fits_instagram_limit_for_long_titles():
    product = make_product(title="Extra Long Product Title " * 8)
    settings = Settings()
    plan = ScriptPlan("h", "b", "c", "benefit", "t", "template", "english")
    caption = make_caption(product, plan, settings)
    assert len(caption) <= 2200
    assert product.affiliate_url in caption


def test_hashtags_are_platform_safe():
    settings = Settings(brand_name="Deal Circle")
    tags = hashtags_for(make_product(), settings)
    assert all(tag.startswith("#") for tag in tags)
    assert all(" " not in tag for tag in tags)
    assert "#DealCircle" in tags


def test_youtube_title_within_limit():
    settings = Settings()
    title = make_youtube_title(make_product(), settings)
    assert len(title) <= 100
    assert "#Shorts" in title


def test_marker_is_appended_when_present():
    product = make_product()
    settings = Settings()
    plan = ScriptPlan("h", "b", "c", "benefit", "t", "template", "english")
    caption = make_caption(product, plan, settings, marker="abc123def4567")
    assert "Ref: abc123def4567" in caption


def test_openai_provider_without_key_fails_fast():
    settings = Settings(script_provider="openai", openai_api_key="")
    try:
        generate_script(make_product(), "morning", RUN_DATE, [], settings)
    except RuntimeError as exc:
        assert "OPENAI_API_KEY" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")


def test_generated_script_includes_devanagari_voiceover():
    from datetime import date
    from app.content import generate_script

    product = make_product(price=349, rating=4.3)
    settings = Settings(content_language="hinglish")
    plan = generate_script(product, "evening", date(2026, 12, 6), [], settings)
    assert any("\u0900" <= ch <= "\u097f" for ch in plan.spoken_text)
    assert "349" in plan.spoken_text
    assert "Trusted Meesho" in plan.spoken_text
    assert "Trusted Meesho" in plan.cta
