from datetime import datetime
from zoneinfo import ZoneInfo
from app.config import settings
from app.models import Product, CandidateScore

SLOT_HINTS = {
    "morning": {"home-kitchen", "daily-use", "travel", "organization"},
    "noon": {"mobile-accessories", "desk", "fashion", "gadgets"},
    "evening": {"home-decor", "fashion", "beauty-accessories", "gifting"},
}

def current_slot(now: datetime | None = None) -> str:
    now = now or datetime.now(ZoneInfo(settings.timezone))
    hour = now.hour
    if hour < 11:
        return "morning"
    if hour < 16:
        return "noon"
    return "evening"

def score_product(p: Product, slot: str) -> CandidateScore:
    # All scores are normalized to 0..1 where possible; unknowns do not receive full credit.
    rating = min(max((p.rating or 0) / 5, 0), 1)
    reviews = min(p.review_count / 1000, 1)
    demand = min(max(p.demand_score, 0), 1)
    trend = min(max(p.trend_score, 0), 1)
    price_value = 1 if p.price <= 499 else (0.75 if p.price <= 999 else 0.45)
    category = p.category.lower().replace("_", "-")
    time_fit = 1.0 if any(h in category for h in SLOT_HINTS.get(slot, set())) else 0.55
    score = 25*demand + 20*trend + 15*rating + 10*reviews + 10*price_value + 20*time_fit
    reasons = [f"time slot fit: {time_fit:.2f}", f"demand signal: {demand:.2f}", f"trend signal: {trend:.2f}"]
    return CandidateScore(product=p, score=round(score, 2), time_slot=slot, reasons=reasons)

def select_best(products: list[Product], slot: str, excluded_ids: set[str] | None = None) -> CandidateScore | None:
    excluded_ids = excluded_ids or set()
    eligible = [
        p for p in products
        if p.available and p.external_id not in excluded_ids
        and p.rating is not None and p.rating >= settings.min_rating
        and p.review_count >= settings.min_reviews
        and bool(str(p.affiliate_url))
    ]
    ranked = sorted((score_product(p, slot) for p in eligible), key=lambda x: x.score, reverse=True)
    if not ranked or ranked[0].score < settings.min_product_score:
        return None
    return ranked[0]
