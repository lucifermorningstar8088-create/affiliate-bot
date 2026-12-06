"""Product research and time-slot scoring.

Scoring uses only data present in the authorized feed. Missing demand, trend,
commission or competition data is treated as unknown and flagged; it is never
invented. Time-slot relevance is inferred from category, tags and title rather
than a fixed category-to-slot table.
"""

from __future__ import annotations

import hashlib
import logging
import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from app.config import Settings
from app.models import Candidate, Product
from app.urls import AffiliateUrlError, validate_affiliate_url

log = logging.getLogger(__name__)

# Use-case taxonomy. A product can map to several use cases; tags are weighted
# more heavily than free-text descriptions.
USE_CASE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "morning-routine": (
        "alarm", "breakfast", "coffee", "toothbrush", "grooming", "makeup",
        "hair", "shower", "wake-up", "morning",
    ),
    "hydration": ("bottle", "flask", "water", "sipper", "tumbler", "hydration"),
    "kitchen": (
        "kitchen", "cookware", "cooking", "chopper", "mixer", "grinder", "utensil",
        "spice", "lunch-box", "tiffin", "storage-container",
    ),
    "organization": (
        "organizer", "storage", "hanger", "rack", "shelf", "holder", "drawer",
        "organiser", "declutter",
    ),
    "home-cleaning": (
        "cleaning", "mop", "brush", "wiper", "dust", "laundry", "detergent",
        "vacuum", "trash",
    ),
    "home-comfort": (
        "cushion", "pillow", "blanket", "throw", "mattress", "curtain", "lamp",
        "light", "fan", "cooler", "comfort",
    ),
    "home-decor": (
        "decor", "decoration", "wall", "frame", "vase", "planter", "artificial",
        "festive", "diwali",
    ),
    "work-desk": (
        "desk", "laptop", "keyboard", "mouse", "monitor", "office", "stationery",
        "notebook", "pen", "work-from-home",
    ),
    "study": ("study", "school", "college", "student", "book", "exam", "tuition"),
    "mobile": (
        "mobile", "phone", "charger", "cable", "power-bank", "earbuds", "headphone",
        "phone-case", "tablet",
    ),
    "travel": (
        "travel", "bag", "backpack", "luggage", "passport", "trip", "carry-on",
        "organizer-pouch", "neck-pillow",
    ),
    "fitness": (
        "gym", "fitness", "yoga", "workout", "dumbbell", "resistance", "mat",
        "sports", "cycling",
    ),
    "fashion": (
        "fashion", "clothing", "shirt", "kurta", "saree", "jeans", "dress",
        "footwear", "shoe", "sandals", "watch", "jewellery", "jewelry", "wallet",
    ),
    "skincare": (
        "skincare", "skin", "face", "cream", "serum", "cleanser", "sunscreen",
        "moisturizer", "beauty",
    ),
    "grooming": ("trimmer", "shaving", "razor", "hair", "beard", "grooming", "nail"),
    "evening-routine": (
        "evening", "night", "bedtime", "sleep", "relax", "wind-down", "candle",
    ),
    "entertainment": (
        "speaker", "bluetooth", "game", "gaming", "movie", "projector", "streaming",
        "party",
    ),
    "gifting": ("gift", "gifting", "hamper", "present", "anniversary", "birthday"),
    "family": ("family", "kids", "baby", "children", "toddler", "parent"),
    "outdoors": ("outdoor", "camping", "garden", "picnic", "beach", "hiking"),
    "commute": ("commute", "bike", "helmet", "car", "metro", "cycle", "scooter"),
}

SLOT_WEIGHTS: dict[str, dict[str, float]] = {
    "morning": {
        "morning-routine": 1.0,
        "hydration": 0.95,
        "kitchen": 0.9,
        "grooming": 0.85,
        "organization": 0.8,
        "fitness": 0.8,
        "skincare": 0.75,
        "commute": 0.7,
        "study": 0.55,
        "travel": 0.6,
    },
    "afternoon": {
        "work-desk": 1.0,
        "study": 0.95,
        "mobile": 0.9,
        "travel": 0.9,
        "kitchen": 0.7,
        "home-cleaning": 0.8,
        "fashion": 0.75,
        "outdoors": 0.8,
        "fitness": 0.65,
        "family": 0.7,
    },
    "evening": {
        "evening-routine": 1.0,
        "home-comfort": 0.95,
        "entertainment": 0.9,
        "home-decor": 0.85,
        "skincare": 0.8,
        "gifting": 0.75,
        "family": 0.8,
        "kitchen": 0.65,
        "fashion": 0.6,
        "organization": 0.6,
    },
}

DEFAULT_SLOT_FIT = 0.45


@dataclass(slots=True)
class RankingResult:
    candidates: list[Candidate] = field(default_factory=list)
    evaluated: int = 0
    rejections: Counter = field(default_factory=Counter)

    def rejection_summary(self, limit: int = 4) -> str:
        if not self.rejections:
            return "no products in feed"
        return "; ".join(
            f"{reason} ({count})" for reason, count in self.rejections.most_common(limit)
        )


def infer_use_cases(product: Product) -> dict[str, float]:
    """Infer use cases from structured data, with tags weighted highest."""
    tag_text = " ".join(product.tags)
    category_text = product.category.replace("_", "-")
    title_text = product.title.lower()
    description_text = product.description[:600].lower()

    scores: dict[str, float] = {}
    for use_case, keywords in USE_CASE_KEYWORDS.items():
        score = 0.0
        for keyword in keywords:
            if keyword in tag_text:
                score = max(score, 1.0)
            if keyword in category_text:
                score = max(score, 0.85)
            if keyword in title_text:
                score = max(score, 0.7)
            if keyword in description_text:
                score = max(score, 0.45)
        if score > 0:
            scores[use_case] = score

    if not scores:
        # Fall back to the category itself so a reasonable product is not
        # automatically discarded, but give it low confidence.
        scores[category_text or "general"] = 0.35
    return scores


def slot_fit(use_cases: dict[str, float], slot: str) -> tuple[float, str]:
    weights = SLOT_WEIGHTS.get(slot, {})
    best = DEFAULT_SLOT_FIT
    best_use_case = "general"
    for use_case, confidence in use_cases.items():
        weight = weights.get(use_case)
        if weight is None:
            continue
        adjusted = weight * (0.65 + 0.35 * confidence)
        if adjusted > best:
            best = adjusted
            best_use_case = use_case
    return min(best, 1.0), best_use_case


def _value_score(price: float) -> tuple[float, str]:
    if price <= 199:
        return 1.0, "under Rs 199"
    if price <= 499:
        return 0.95, "under Rs 499"
    if price <= 999:
        return 0.8, "under Rs 999"
    if price <= 1999:
        return 0.6, "under Rs 2,000"
    if price <= 4999:
        return 0.35, "under Rs 5,000"
    return 0.15, "over Rs 5,000"


def _deterministic_jitter(run_date: date, slot: str, external_id: str) -> float:
    digest = hashlib.sha256(f"{run_date.isoformat()}:{slot}:{external_id}".encode()).digest()
    return int.from_bytes(digest[:2], "big") / 65535.0 * 2.0


def score_product(
    product: Product,
    slot: str,
    *,
    run_date: date,
    category_usage: dict[str, int],
    settings: Settings,
    live: bool,
) -> Candidate:
    use_cases = infer_use_cases(product)
    fit, best_use_case = slot_fit(use_cases, slot)

    reasons: list[str] = []
    warnings: list[str] = []
    components: dict[str, float] = {}

    if product.demand_score is None:
        demand = 0.5
        components["demand"] = 9.0
        warnings.append("demand signal unknown")
        reasons.append("demand: unknown")
    else:
        demand = product.demand_score
        components["demand"] = 18.0 * demand
        source = product.signal_sources.get("demand", "source not stated")
        reasons.append(f"demand {demand:.2f} ({source})")

    if product.trend_score is None:
        trend = 0.5
        components["trend"] = 7.0
        warnings.append("trend signal unknown")
        reasons.append("trend: unknown")
    else:
        trend = product.trend_score
        components["trend"] = 14.0 * trend
        source = product.signal_sources.get("trend", "source not stated")
        reasons.append(f"trend {trend:.2f} ({source})")

    rating = product.rating or 0.0
    components["rating"] = 14.0 * min(rating / 5.0, 1.0)
    if product.rating is not None:
        reasons.append(f"rating {product.rating:.1f}/5")

    if product.review_count is None:
        components["reviews"] = 4.5
        warnings.append("review count unknown")
        reasons.append("reviews: unknown")
    else:
        review_strength = min(math.log1p(product.review_count) / math.log1p(5000), 1.0)
        components["reviews"] = 9.0 * review_strength
        reasons.append(f"{product.review_count:,} reviews")

    value, value_label = _value_score(product.price)
    components["value"] = 8.0 * value
    reasons.append(f"price Rs {product.price:,.0f} ({value_label})")

    components["slot"] = 20.0 * fit
    reasons.append(f"slot fit {fit:.2f} ({best_use_case})")

    components["availability"] = 3.0 if product.available else 0.0

    if product.commission_rate is None:
        components["commission"] = 2.0
    else:
        components["commission"] = 4.0 * min(product.commission_rate / 0.10, 1.0)
        reasons.append(f"commission {product.commission_rate * 100:.1f}%")

    usage = int(category_usage.get(product.category, 0))
    diversity = 3.0 if usage == 0 else -min(usage * 4.0, 12.0)
    if usage == 0:
        reasons.append("category is fresh")
    else:
        reasons.append(f"category used {usage}x recently ({diversity:+.0f})")

    competition_penalty = 0.0
    if product.competition_score is not None:
        competition_penalty = 8.0 * product.competition_score
        reasons.append(f"competition {product.competition_score:.2f}")

    jitter = _deterministic_jitter(run_date, slot, product.external_id)
    score = (
        sum(components.values())
        + diversity
        - competition_penalty
        + jitter
    )
    score = round(max(0.0, min(score, 100.0)), 2)

    # Eligibility gates. These are quality and compliance gates, not taste.
    blockers: list[str] = []
    if not product.available:
        blockers.append("not available")
    if not product.image_urls:
        blockers.append("no product image")
    try:
        validate_affiliate_url(product.affiliate_url, settings.allowed_affiliate_domains)
    except AffiliateUrlError as exc:
        blockers.append(str(exc))
    if product.rating is None:
        blockers.append("rating unknown")
    elif product.rating < settings.min_rating:
        blockers.append(f"rating below {settings.min_rating}")
    if product.review_count is not None and product.review_count < settings.min_reviews:
        blockers.append(f"fewer than {settings.min_reviews} reviews")
    if settings.require_verified_signals and (
        product.demand_score is None or product.trend_score is None
    ):
        blockers.append("verified demand/trend required")
    if live and product.is_sample:
        blockers.append("sample data cannot be published live")
    if score < settings.min_product_score:
        blockers.append(f"score {score:.1f} below {settings.min_product_score:.1f}")

    return Candidate(
        product=product,
        score=score,
        components={key: round(value, 2) for key, value in components.items()},
        reasons=reasons,
        warnings=warnings,
        use_cases=use_cases,
        category_usage=usage,
        eligible=not blockers,
        blockers=blockers,
    )


def rank_products(
    products: list[Product],
    slot: str,
    *,
    run_date: date,
    category_usage: dict[str, int],
    settings: Settings,
    live: bool,
) -> RankingResult:
    result = RankingResult(evaluated=len(products))
    for product in products:
        candidate = score_product(
            product,
            slot,
            run_date=run_date,
            category_usage=category_usage,
            settings=settings,
            live=live,
        )
        if not candidate.eligible:
            reason = candidate.blockers[0] if candidate.blockers else "ineligible"
            result.rejections[reason] += 1
            continue
        result.candidates.append(candidate)

    result.candidates.sort(key=lambda candidate: candidate.score, reverse=True)
    return result
