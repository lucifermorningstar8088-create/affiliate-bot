"""Grounded script, caption and metadata generation.

Scripts are built only from feed facts (title, category, price, rating, review
count, tags). An optional OpenAI-compatible model can rewrite the copy, but its
output passes the same validation as the deterministic template path. Invalid
model output falls back to a template instead of publishing unsupported claims.
"""

from __future__ import annotations

import json
import logging
import random
import re
from datetime import date

import httpx

from app.config import Settings
from app.models import Product, ScriptPlan
from app.urls import is_meesho_url
from app.research import SLOT_WEIGHTS, infer_use_cases, slot_fit
from app.retry import is_retryable_http, retry_call
from app.urls import is_meesho_url

log = logging.getLogger(__name__)

BANNED_CLAIMS = re.compile(
    r"(?i)\b("
    r"best|number one|#1|guaranteed|guarantee|100%|free|cheapest|lowest price|"
    r"must[- ]?have|game[- ]?changer|revolutionary|miracle|cure|cures|treat|treats|"
    r"heal|heals|doctor|clinically|dermatologist|weight loss|fat loss|"
    r"hurry|today only|limited stock|last chance|selling fast|"
    r"sabse|sasta|guaranteed|ilaj|ekdum free"
    r")\b"
)

FIRST_PERSON_CLAIMS = re.compile(
    r"(?i)\b(i (bought|tested|tried|use|own|ordered)|maine (kharida|try kiya|use kiya))\b"
)

EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF]"
)

AI_TELLS = {
    "utilize": "use",
    "utilizes": "uses",
    "leverage": "use",
    "leverages": "uses",
    "seamless": "simple",
    "seamlessly": "easily",
    "elevate": "improve",
    "elevates": "improves",
    "delve into": "look at",
    "dive into": "look at",
    "unlock": "get",
    "unlocks": "gives you",
    "game-changer": "useful find",
    "game changer": "useful find",
    "must-have": "useful",
    "must have": "useful",
    "revolutionary": "useful",
    "cutting-edge": "modern",
    "state-of-the-art": "modern",
    "in today's fast-paced world": "",
    "look no further": "",
    "the perfect solution": "a practical option",
}

HOOKS = {
    "english": {
        "morning": [
            "Mornings are easier when one thing is already sorted.",
            "Here is a small find for the busiest part of your day.",
            "If your morning always feels rushed, take a look at this.",
            "This is the kind of thing you reach for before you leave.",
        ],
        "afternoon": [
            "Half the day is gone. This one still earns its place.",
            "Long work hours need small upgrades, not big ones.",
            "This one is for the desk, the commute, or both.",
            "A practical find for the middle of your day.",
        ],
        "evening": [
            "Evenings should feel slower than the rest of the day.",
            "Here is a small find for the wind-down part of your day.",
            "This is the kind of thing that makes home time better.",
            "Before the day ends, one useful find worth a look.",
        ],
    },
    "hinglish": {
        "morning": [
            "Subah ki bhaag-daud mein ek cheez kam.",
            "Subah ke liye chhota sa upgrade.",
            "Agar subah hamesha jaldi mein nikal jaati hai, ye dekho.",
            "Ghar se nikalne se pehle jo cheez kaam aaye.",
        ],
        "afternoon": [
            "Din ka aadha hissa nikal chuka hai. Ye phir bhi kaam ka hai.",
            "Lunch ke baad ka time thoda easy ho sakta hai.",
            "Desk ho ya commute, ye dono mein fit baithta hai.",
            "Din ke beech ke kaam ke liye ek practical find.",
        ],
        "evening": [
            "Shaam ko ghar ka time thoda better ho sakta hai.",
            "Din khatam hone se pehle ek useful find.",
            "Wind-down routine ke liye chhoti si cheez.",
            "Ghar lautne ke baad ka time iske saath simple lagta hai.",
        ],
    },
}

BENEFITS = {
    "morning-routine": {
        "english": "a simple pick for your morning routine",
        "hinglish": "morning routine ke liye ek simple pick",
    },
    "hydration": {
        "english": "a handy way to keep water within reach",
        "hinglish": "paani paas rakhne ka handy tareeka",
    },
    "kitchen": {
        "english": "a practical addition to your kitchen",
        "hinglish": "kitchen ke daily kaam ke liye practical pick",
    },
    "organization": {
        "english": "a simple way to keep everyday things together",
        "hinglish": "roz ki cheezein ek jagah rakhne ka simple tareeka",
    },
    "home-cleaning": {
        "english": "a straightforward helper for everyday cleaning",
        "hinglish": "roz ki safai ke liye seedha helper",
    },
    "home-comfort": {
        "english": "a small upgrade for home comfort",
        "hinglish": "ghar ko thoda comfortable banane ke liye",
    },
    "home-decor": {
        "english": "an easy way to change up a corner of your home",
        "hinglish": "ghar ke kisi corner ko badalne ka easy tareeka",
    },
    "work-desk": {
        "english": "a practical addition to your desk",
        "hinglish": "desk ke liye ek practical addition",
    },
    "study": {
        "english": "a useful pick for study sessions",
        "hinglish": "study sessions ke liye useful pick",
    },
    "mobile": {
        "english": "handy for everyday phone use",
        "hinglish": "roz ke phone use ke liye handy",
    },
    "travel": {
        "english": "easy to carry when you are on the move",
        "hinglish": "travel mein saath rakhne ke liye easy",
    },
    "fitness": {
        "english": "a simple fit for a home workout routine",
        "hinglish": "home workout routine mein simple fit",
    },
    "fashion": {
        "english": "an easy everyday style pick",
        "hinglish": "roz ke look ke liye easy pick",
    },
    "skincare": {
        "english": "a straightforward addition to a skincare routine",
        "hinglish": "skincare routine mein seedha addition",
    },
    "grooming": {
        "english": "a practical grooming pick",
        "hinglish": "grooming ke liye practical pick",
    },
    "evening-routine": {
        "english": "a small addition to your wind-down routine",
        "hinglish": "wind-down routine ke liye chhota addition",
    },
    "entertainment": {
        "english": "a relaxed-evening kind of pick",
        "hinglish": "relaxed evening ke liye ek pick",
    },
    "gifting": {
        "english": "a simple gifting option to keep in mind",
        "hinglish": "gifting ke liye simple option",
    },
    "family": {
        "english": "a useful pick for family routines",
        "hinglish": "family routines ke liye useful pick",
    },
    "outdoors": {
        "english": "handy for outdoor plans",
        "hinglish": "outdoor plans ke liye handy",
    },
    "commute": {
        "english": "handy for the daily commute",
        "hinglish": "daily commute ke liye handy",
    },
    "general": {
        "english": "a practical everyday pick",
        "hinglish": "roz ke kaam ka practical pick",
    },
}

BODY_TEMPLATES = {
    "english": [
        "This is the {title}. It is {benefit}.",
        "Meet the {title}, {benefit}. It costs Rs {price}.",
        "Take the {title}. {benefit_cap}, and the price is Rs {price}.",
        "This is the {title}, {benefit}, priced at Rs {price}.",
    ],
    "hinglish": [
        "Ye hai {title}. {benefit_cap}.",
        "Ye {title} dekho. {benefit_cap}, aur price hai Rs {price}.",
        "Ek {title}, {benefit}. Rs {price} mein.",
        "{title} ke liye ek look. {benefit_cap}, price Rs {price}.",
    ],
}

CTA_TEMPLATES = {
    "english": [
        "Trusted Meesho link is in the caption.",
        "Check the caption for the trusted Meesho link.",
        "Trusted Meesho deal link is in the caption.",
    ],
    "hinglish": [
        "Trusted Meesho link caption mein hai.",
        "Trusted Meesho price aur link caption mein hai.",
        "Trusted Meesho se lena ho to link caption mein hai.",
    ],
}


def _language(settings: Settings) -> str:
    return settings.content_language


def clean_product_title(title: str, limit: int = 95) -> str:
    text = " ".join(title.replace("\n", " ").split())
    text = text.replace("<", "").replace(">", "")
    if len(text) <= limit:
        return text
    clipped = text[:limit].rsplit(" ", 1)[0].rstrip(" ,.-")
    return clipped or text[:limit]


def short_title(title: str, limit: int = 46) -> str:
    text = clean_product_title(title, limit=200)
    if len(text) <= limit:
        return text
    clipped = text[:limit].rsplit(" ", 1)[0].rstrip(" ,.-")
    return clipped or text[:limit]


def choose_benefit(product: Product, slot: str, language: str) -> str:
    use_cases = infer_use_cases(product)
    _, best_use_case = slot_fit(use_cases, slot)
    phrase = BENEFITS.get(best_use_case, BENEFITS["general"]).get(language)
    if not phrase:
        phrase = BENEFITS[best_use_case]["english"]
    return phrase


def _capitalize(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


def _allowed_digit_sequences(product: Product) -> set[str]:
    values = {f"{product.price:.0f}", product.title}
    if product.description:
        values.add(product.description)
    if product.rating is not None:
        values.add(f"{product.rating:g}")
    if product.review_count is not None:
        values.add(str(product.review_count))
        values.add(f"{product.review_count:,}")
    digits: set[str] = set()
    for value in values:
        digits.update(re.findall(r"\d+", value))
    return digits


def validate_script(text: str, product: Product, settings: Settings) -> list[str]:
    errors: list[str] = []
    words = text.split()
    if len(words) < settings.script_min_words:
        errors.append(f"too short ({len(words)} words)")
    if len(words) > settings.script_max_words:
        errors.append(f"too long ({len(words)} words)")
    if re.search(r"https?://|www\.", text, re.I):
        errors.append("contains a URL")
    if "#" in text:
        errors.append("contains a hashtag")
    if EMOJI_RE.search(text):
        errors.append("contains emoji")
    match = BANNED_CLAIMS.search(text)
    if match:
        errors.append(f"unsupported claim: {match.group(0)}")
    if FIRST_PERSON_CLAIMS.search(text):
        errors.append("implies a personal test or purchase")
    allowed = _allowed_digit_sequences(product)
    used = set(re.findall(r"\d+", text))
    invented = used - allowed
    if invented:
        errors.append(f"numbers not in feed facts: {', '.join(sorted(invented))}")
    tail = " ".join(words[-12:]).lower()
    if "caption" not in tail and "link" not in tail:
        errors.append("missing a caption/link call to action")
    return errors


def humanize(text: str, language: str) -> str:
    result = text.replace("\u2014", ",").replace("\u2013", ",")
    result = re.sub(r"\s*,\s*,", ",", result)
    for phrase, replacement in AI_TELLS.items():
        result = re.sub(rf"(?i)\b{re.escape(phrase)}\b", replacement, result)
    if language == "english":
        contractions = {
            r"\bit is\b": "it's",
            r"\byou will\b": "you'll",
            r"\bdo not\b": "don't",
            r"\bdoes not\b": "doesn't",
            r"\bcannot\b": "can't",
            r"\bthat is\b": "that's",
        }
        for pattern, replacement in contractions.items():
            result = re.sub(pattern, replacement, result, flags=re.I)
    result = re.sub(r"!", "", result)
    result = re.sub(r"\s+", " ", result).strip()
    return result


def _too_similar(text: str, recent: list[str], threshold: float = 0.72) -> bool:
    if not recent:
        return False
    normalized = re.sub(r"[^a-z0-9\s]", " ", text.lower()).split()
    tokens = set(normalized)
    opening = " ".join(normalized[:6])
    for previous in recent:
        prev_norm = re.sub(r"[^a-z0-9\s]", " ", previous.lower()).split()
        prev_tokens = set(prev_norm)
        if opening and opening == " ".join(prev_norm[:6]):
            return True
        union = tokens | prev_tokens
        if union and len(tokens & prev_tokens) / len(union) > threshold:
            return True
    return False


def _template_script(
    product: Product,
    slot: str,
    run_date: date,
    settings: Settings,
    recent: list[str],
    nonce: str,
) -> ScriptPlan:
    language = _language(settings)
    benefit = choose_benefit(product, slot, language)
    title = short_title(product.title, limit=58)
    price = f"{product.price:,.0f}"
    hooks = HOOKS[language].get(slot) or HOOKS[language]["evening"]
    bodies = BODY_TEMPLATES[language]
    ctas = CTA_TEMPLATES[language]

    rng = random.Random(
        f"{product.external_id}:{slot}:{run_date.isoformat()}:{nonce}".encode("utf-8")
    )

    best: ScriptPlan | None = None
    for _ in range(18):
        hook = rng.choice(hooks)
        body_template = rng.choice(bodies)
        body = body_template.format(
            title=title,
            benefit=benefit,
            benefit_cap=_capitalize(benefit),
            price=price,
        )
        if rng.random() < 0.45 and product.rating is not None and product.review_count:
            rating_line = (
                f"It is rated {product.rating:.1f} by {product.review_count:,} shoppers."
                if language == "english"
                else f"{product.rating:.1f} rating, {product.review_count:,} reviews."
            )
            body = f"{body} {rating_line}"
        cta = rng.choice(ctas)
        plan = ScriptPlan(
            hook=hook,
            body=body,
            cta=cta,
            benefit=benefit,
            variant=f"{slot}:{abs(hash((hook, body, cta))) % 100000}",
            provider="template",
            language=language,
        )
        text = humanize(plan.text, language)
        if not validate_script(text, product, settings) and not _too_similar(text, recent):
            best = plan
            break
        if best is None and not validate_script(text, product, settings):
            best = plan

    if best is None:
        raise RuntimeError("Template script failed validation; check script word limits")

    best.hook = humanize(best.hook, language)
    best.body = humanize(best.body, language)
    best.cta = humanize(best.cta, language)
    best.benefit = benefit
    best.voice_text = build_hindi_voiceover(product, slot, best)
    return best


_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

_HINDI_HOOKS = {
    "morning": "सुबह के रूटीन के लिए एक काम का बजट प्रोडक्ट।",
    "afternoon": "दोपहर की सबसे शानदार बजट डील यहाँ है।",
    "evening": "शाम की ट्रेंडिंग बजट डील देख लीजिए।",
}


def build_hindi_voiceover(product: Product, slot: str, plan: ScriptPlan) -> str:
    """Build fluent Devanagari Hindi text for ElevenLabs multilingual TTS."""
    title = clean_product_title(product.title, limit=65)
    price = str(int(round(product.price)))
    hook = _HINDI_HOOKS.get(slot, _HINDI_HOOKS["evening"])
    rating_part = (
        f" इसकी {product.rating:.1f} स्टार रेटिंग है।"
        if product.rating is not None
        else ""
    )
    return (
        f"{hook} {title} सिर्फ {price} रुपये में मिल रहा है।{rating_part} "
        "Trusted Meesho का लिंक नीचे कैप्शन में दिया है।"
    )


def _llm_prompt(product: Product, slot: str, settings: Settings) -> str:
    use_cases = infer_use_cases(product)
    benefit_hint = choose_benefit(product, slot, _language(settings))
    facts = {
        "product_title": clean_product_title(product.title),
        "category": product.category,
        "tags": product.tags[:12],
        "price_inr": round(product.price, 2),
        "rating": product.rating,
        "review_count": product.review_count,
        "time_slot": slot,
        "likely_use_cases": sorted(use_cases, key=use_cases.get, reverse=True)[:4],
        "benefit_hint": benefit_hint,
        "language": _language(settings),
    }
    return (
        "Write a spoken voiceover for a 15-second vertical product video.\n"
        f"FACTS (use nothing else): {json.dumps(facts, ensure_ascii=False)}\n"
        "Rules:\n"
        f"- {settings.script_min_words} to {settings.script_max_words} words total.\n"
        "- Sound like a person talking, not an ad read.\n"
        "- Start with a hook that is not a question.\n"
        "- Mention the exact product title once, the real price, and a neutral benefit.\n"
        "- End by telling the viewer the link is in the caption.\n"
        "- Mention 'Trusted Meesho' naturally in the cta.\n"
        "- Also provide voice_hindi: a fluent 25 to 38 word spoken Hindi script in Devanagari (देवनागरी) script mentioning the product, real price in रुपये, and Trusted Meesho.\n"
        "- Do not invent discounts, stock levels, test results, health claims or personal use.\n"
        "- No hashtags, emojis, URLs, exclamation marks, or urgency phrases.\n"
        "- Use only numbers present in the facts.\n"
        f"- Write hook, body, cta in {'Hinglish (Roman script)' if _language(settings) == 'hinglish' else 'English'}.\n"
        'Return strict JSON: {"hook": "...", "body": "...", "cta": "...", "voice_hindi": "..."}'
    )


def _llm_script(
    product: Product,
    slot: str,
    settings: Settings,
    recent: list[str],
) -> ScriptPlan:
    payload = {
        "model": settings.openai_model,
        "temperature": 0.85,
        "max_tokens": 600,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You write short, grounded product voiceovers. You never invent claims. "
                    "You return JSON only."
                ),
            },
            {"role": "user", "content": _llm_prompt(product, slot, settings)},
        ],
    }

    api_keys = settings.openai_api_keys
    data: dict | None = None
    last_error: Exception | None = None
    for key_index, api_key in enumerate(api_keys, start=1):
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": settings.http_user_agent,
        }

        def _call(req_headers: dict[str, str] = headers) -> dict:
            with httpx.Client(timeout=settings.openai_timeout_seconds) as client:
                response = client.post(
                    f"{settings.openai_base_url.rstrip('/')}/chat/completions",
                    headers=req_headers,
                    json=payload,
                )
                response.raise_for_status()
                return response.json()

        try:
            data = retry_call(
                _call,
                attempts=settings.max_retries,
                base_seconds=settings.retry_base_seconds,
                retry_on=is_retryable_http,
                description=f"Script model request (key #{key_index})",
            )
            break
        except Exception as exc:  # noqa: BLE001 - try next configured LLM key
            last_error = exc
            log.warning("Script model key #%s failed: %s", key_index, exc)

    if data is None:
        raise RuntimeError(f"All LLM keys failed: {last_error}")
    content = data["choices"][0]["message"]["content"].strip()
    content = re.sub(r"^```(?:json)?|```$", "", content, flags=re.M).strip()
    match = re.search(r"\{.*\}", content, re.S)
    if not match:
        raise ValueError("model did not return JSON")
    parsed = json.loads(match.group(0))
    plan = ScriptPlan(
        hook=str(parsed.get("hook", "")).strip(),
        body=str(parsed.get("body", "")).strip(),
        cta=str(parsed.get("cta", "")).strip(),
        benefit=choose_benefit(product, slot, _language(settings)),
        variant=f"llm:{settings.openai_model}",
        provider=f"openai:{settings.openai_model}",
        language=_language(settings),
    )
    plan.hook = humanize(plan.hook, plan.language)
    plan.body = humanize(plan.body, plan.language)
    plan.cta = humanize(plan.cta, plan.language)
    errors = validate_script(plan.text, product, settings)
    if _too_similar(plan.text, recent):
        errors.append("too similar to a recent script")
    if errors:
        raise ValueError("; ".join(errors))
    voice_hindi = str(parsed.get("voice_hindi", "")).strip()
    if voice_hindi and _DEVANAGARI_RE.search(voice_hindi) and 15 <= len(voice_hindi.split()) <= 50:
        plan.voice_text = voice_hindi
    else:
        plan.voice_text = build_hindi_voiceover(product, slot, plan)
    return plan


def generate_script(
    product: Product,
    slot: str,
    run_date: date,
    recent_scripts: list[str],
    settings: Settings,
    *,
    nonce: str = "",
) -> ScriptPlan:
    if settings.script_provider == "openai":
        if not settings.openai_api_keys:
            raise RuntimeError("SCRIPT_PROVIDER=openai but OPENAI_API_KEY is empty")
        try:
            return _llm_script(product, slot, settings, recent_scripts)
        except Exception as exc:  # noqa: BLE001 - provider failure must not publish bad copy
            log.warning("Model script rejected or unavailable (%s); using template fallback", exc)
    return _template_script(product, slot, run_date, settings, recent_scripts, nonce)


def has_img(product: Product) -> bool:
    return bool(product.image_urls)


def hashtags_for(product: Product, settings: Settings) -> list[str]:
    tags = ["#ProductFinds", "#OnlineShopping", "#Shorts", "#Reels", "#ad"]
    if is_meesho_url(product.affiliate_url) or "meesho" in product.source.lower():
        tags.insert(0, "#Meesho")
        tags.insert(1, "#MeeshoFinds")
    category_tag = re.sub(r"[^A-Za-z0-9]", "", product.category.title())
    if category_tag and f"#{category_tag}" not in tags:
        tags.append(f"#{category_tag}")
    if settings.brand_name:
        brand_tag = re.sub(r"[^A-Za-z0-9]", "", settings.brand_name.title())
        if brand_tag:
            tags.append(f"#{brand_tag}")
    return tags


def make_caption(product: Product, plan: ScriptPlan, settings: Settings, marker: str = "") -> str:
    title = clean_product_title(product.title, limit=180)
    benefit = _capitalize(plan.benefit).rstrip(".")
    tags = " ".join(hashtags_for(product, settings))
    shop_label = "Trusted Meesho link" if is_meesho_url(product.affiliate_url) else "Shop here"
    lines = [
        title,
        "",
        f"{benefit}.",
        "",
        f"{shop_label}: {product.affiliate_url}",
        "",
        settings.affiliate_disclosure,
        "",
        tags,
    ]
    if marker:
        lines.extend(["", f"Ref: {marker}"])
    caption = "\n".join(lines).strip()
    if len(caption) > 2100:
        # Keep the link and disclosure; trim only the title.
        title = clean_product_title(product.title, limit=80)
        lines[0] = title
        caption = "\n".join(lines).strip()
    return caption


def make_youtube_title(product: Product, settings: Settings) -> str:
    title = clean_product_title(product.title, limit=78)
    title = re.sub(r"#shorts?\b", "", title, flags=re.I).strip(" -|")
    suffix = " #Shorts"
    if settings.brand_name:
        brand_part = f" | {settings.brand_name}"
        room = 100 - len(suffix) - len(brand_part)
        title = title[: max(10, room)].rstrip()
        return f"{title}{brand_part}{suffix}"
    return f"{title[: 100 - len(suffix)]}{suffix}"
