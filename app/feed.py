"""Authorized product feed ingestion.

Supported inputs:
- HTTP(S) JSON feed (array, or object with an ``items``/``products`` array)
- HTTP(S) or local CSV
- Local JSON/CSV file for testing and manual imports

The feed is the only source of products and affiliate links. This module never
scrapes Meesho, never invents tracking parameters, and never fills missing
signals with made-up values.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from app.config import Settings
from app.models import Product
from app.retry import retry_call, is_retryable_http

log = logging.getLogger(__name__)

MAX_FEED_ITEMS = 5000


class FeedError(RuntimeError):
    pass


@dataclass(slots=True)
class FeedResult:
    products: list[Product]
    rejected: list[dict[str, str]] = field(default_factory=list)
    source: str = ""
    fetched_at: datetime | None = None
    raw_item_count: int = 0


FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "external_id": ("external_id", "id", "product_id", "sku", "catalog_id"),
    "title": ("title", "name", "product_name", "product_title"),
    "url": ("url", "product_url", "product_link", "web_url"),
    "affiliate_url": ("affiliate_url", "affiliate_link", "tracked_url", "tracking_url"),
    "image_urls": ("image_urls", "images", "image_url", "image", "image_links"),
    "price": ("price", "selling_price", "offer_price", "sale_price"),
    "currency": ("currency", "currency_code"),
    "rating": ("rating", "average_rating", "avg_rating"),
    "review_count": ("review_count", "reviews", "rating_count", "review_total"),
    "category": ("category", "category_name", "primary_category"),
    "tags": ("tags", "labels", "use_cases", "keywords"),
    "description": ("description", "short_description", "summary"),
    "available": ("available", "in_stock", "is_available"),
    "demand_score": ("demand_score", "demand", "popularity_score", "popularity"),
    "trend_score": ("trend_score", "trend", "momentum", "trend_momentum"),
    "competition_score": (
        "competition_score",
        "competition",
        "saturation",
        "content_saturation",
    ),
    "commission_rate": ("commission_rate", "commission", "affiliate_commission"),
    "signal_sources": ("signal_sources", "sources", "data_sources"),
    "observed_at": ("observed_at", "updated_at", "observed"),
    "source": ("source", "feed_source"),
    "is_sample": ("is_sample", "sample"),
}


def _pick(item: dict[str, Any], field_name: str) -> Any:
    for key in FIELD_ALIASES[field_name]:
        if key in item and item[key] not in (None, ""):
            return item[key]
    return None


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().lower()
    text = (
        text.replace("₹", "")
        .replace("rs.", "")
        .replace("rs", "")
        .replace(",", "")
        .replace("inr", "")
        .strip()
    )
    try:
        return float(text)
    except ValueError:
        return None


def _as_int(value: Any) -> int | None:
    number = _as_float(value)
    if number is None:
        return None
    return int(number)


def _as_bool(value: Any, default: bool = True) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in {"0", "false", "no", "out_of_stock", "unavailable"}


def _as_list(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [str(entry).strip() for entry in value if str(entry).strip()]
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    return [str(entry).strip() for entry in parsed if str(entry).strip()]
            except ValueError:
                pass
        import re

        return [part.strip() for part in re.split(r"[,|;]", stripped) if part.strip()]
    return [str(value).strip()]


def _as_dict(value: Any) -> dict[str, str]:
    if isinstance(value, dict):
        return {str(key): str(entry) for key, entry in value.items() if entry is not None}
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return {str(key): str(entry) for key, entry in parsed.items() if entry is not None}
        except ValueError:
            return {}
    return {}


def _as_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _normalize_item(
    item: dict[str, Any],
    *,
    default_source: str,
    default_sample: bool,
) -> dict[str, Any]:
    image_urls = _as_list(_pick(item, "image_urls"))
    data = {
        "external_id": str(_pick(item, "external_id") or "").strip(),
        "title": str(_pick(item, "title") or "").strip(),
        "url": str(_pick(item, "url") or "").strip(),
        "affiliate_url": str(_pick(item, "affiliate_url") or "").strip(),
        "image_urls": image_urls,
        "price": _as_float(_pick(item, "price")),
        "currency": str(_pick(item, "currency") or "INR").upper(),
        "rating": _as_float(_pick(item, "rating")),
        "review_count": _as_int(_pick(item, "review_count")),
        "category": str(_pick(item, "category") or "general").strip().lower(),
        "tags": _as_list(_pick(item, "tags")),
        "description": str(_pick(item, "description") or "").strip(),
        "available": _as_bool(_pick(item, "available"), default=True),
        "demand_score": _as_float(_pick(item, "demand_score")),
        "trend_score": _as_float(_pick(item, "trend_score")),
        "competition_score": _as_float(_pick(item, "competition_score")),
        "commission_rate": _as_float(_pick(item, "commission_rate")),
        "signal_sources": _as_dict(_pick(item, "signal_sources")),
        "observed_at": _as_datetime(_pick(item, "observed_at")),
        "source": str(_pick(item, "source") or default_source),
        "is_sample": _as_bool(_pick(item, "is_sample"), default=default_sample),
        "raw": item,
    }
    if data["price"] is None:
        raise ValueError("missing or invalid price")
    if not data["external_id"]:
        raise ValueError("missing external_id")
    if not data["affiliate_url"]:
        raise ValueError("missing affiliate_url (product URL is not accepted as a fallback)")
    return data


def parse_json_payload(payload: Any, *, default_source: str, default_sample: bool) -> tuple[list[dict], list[dict[str, str]]]:
    meta: dict[str, Any] = {}
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        meta = payload
        items = payload.get("items") or payload.get("products") or payload.get("data")
    else:
        raise FeedError("Feed JSON must be an array or an object containing items/products/data")
    if not isinstance(items, list):
        raise FeedError("Feed JSON does not contain a list of products")
    if len(items) > MAX_FEED_ITEMS:
        raise FeedError(f"Feed contains {len(items)} items; limit is {MAX_FEED_ITEMS}")

    source = str(meta.get("source") or default_source)
    sample = bool(meta.get("is_sample") or default_sample)
    products: list[dict] = []
    rejected: list[dict[str, str]] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            rejected.append({"index": str(index), "reason": "item is not an object"})
            continue
        try:
            products.append(
                _normalize_item(item, default_source=source, default_sample=sample)
            )
        except Exception as exc:  # noqa: BLE001 - rejected rows are data, not crashes
            rejected.append({"index": str(index), "reason": str(exc)})
    return products, rejected


def parse_csv_text(text: str, *, default_source: str, default_sample: bool) -> tuple[list[dict], list[dict[str, str]]]:
    reader = csv.DictReader(io.StringIO(text))
    items = list(reader)
    if len(items) > MAX_FEED_ITEMS:
        raise FeedError(f"CSV contains {len(items)} rows; limit is {MAX_FEED_ITEMS}")
    products: list[dict] = []
    rejected: list[dict[str, str]] = []
    for index, item in enumerate(items):
        try:
            products.append(
                _normalize_item(item, default_source=default_source, default_sample=default_sample)
            )
        except Exception as exc:  # noqa: BLE001
            rejected.append({"index": str(index), "reason": str(exc)})
    return products, rejected


def _fetch_text(settings: Settings) -> tuple[str, str, bool]:
    """Return (text, source_label, is_sample)."""
    if settings.product_feed_url:
        url = settings.product_feed_url
        is_sample = url.startswith("sample://")
        if is_sample:
            sample_path = Path(__file__).resolve().parent.parent / "data" / "sample_products.json"
            if not sample_path.is_file():
                raise FeedError(f"Sample feed requested but {sample_path} is missing")
            return sample_path.read_text(encoding="utf-8"), "sample_feed", True
        if not url.startswith(("http://", "https://")):
            raise FeedError("PRODUCT_FEED_URL must use http(s) or sample://")

        headers = {
            "Accept": "application/json, text/csv;q=0.9, */*;q=0.5",
            "User-Agent": settings.http_user_agent,
        }
        if settings.product_feed_bearer_token:
            headers["Authorization"] = f"Bearer {settings.product_feed_bearer_token}"

        def _download() -> str:
            with httpx.Client(
                timeout=settings.feed_timeout_seconds,
                follow_redirects=True,
                headers=headers,
            ) as client:
                with client.stream("GET", url) as response:
                    response.raise_for_status()
                    declared = response.headers.get("content-length")
                    if declared and int(declared) > settings.feed_max_bytes:
                        raise FeedError(
                            f"Feed is larger than FEED_MAX_BYTES ({settings.feed_max_bytes})"
                        )
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > settings.feed_max_bytes:
                            raise FeedError(
                                f"Feed exceeded FEED_MAX_BYTES ({settings.feed_max_bytes})"
                            )
                        chunks.append(chunk)
                    encoding = response.encoding or "utf-8"
                    return b"".join(chunks).decode(encoding, errors="replace")

        text = retry_call(
            _download,
            attempts=settings.max_retries,
            base_seconds=settings.retry_base_seconds,
            retry_on=is_retryable_http,
            description="Product feed download",
        )
        return text, url, False

    if settings.product_feed_file:
        path = Path(settings.product_feed_file).expanduser()
        if not path.is_file():
            raise FeedError(f"PRODUCT_FEED_FILE does not exist: {path}")
        sample = "sample" in path.name.lower()
        return path.read_text(encoding="utf-8"), str(path), sample

    raise FeedError(
        "No product feed configured. Set PRODUCT_FEED_URL, PRODUCT_FEED_FILE, "
        "or import products with the CLI."
    )


def load_feed(settings: Settings) -> FeedResult:
    text, source, is_sample = _fetch_text(settings)
    stripped = text.lstrip()
    feed_format = settings.product_feed_format
    if feed_format == "auto":
        feed_format = "json" if stripped[:1] in {"[", "{"} else "csv"

    if feed_format == "json":
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise FeedError(f"Feed is not valid JSON: {exc}") from exc
        rows, rejected = parse_json_payload(
            payload,
            default_source=settings.product_feed_source,
            default_sample=is_sample,
        )
    else:
        rows, rejected = parse_csv_text(
            text,
            default_source=settings.product_feed_source,
            default_sample=is_sample,
        )

    products: list[Product] = []
    for row in rows:
        try:
            products.append(Product.model_validate(row))
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else {}
            rejected.append(
                {
                    "index": str(row.get("external_id", "?")),
                    "reason": f"{'.'.join(str(part) for part in first.get('loc', ()))}: {first.get('msg', 'invalid')}",
                }
            )

    if rejected:
        preview = "; ".join(f"{entry['index']}: {entry['reason']}" for entry in rejected[:5])
        log.warning("Feed rejected %s of %s items: %s", len(rejected), len(rows), preview)

    log.info("Loaded %s products from %s (%s rejected)", len(products), source, len(rejected))
    return FeedResult(
        products=products,
        rejected=rejected,
        source=source,
        fetched_at=datetime.now().astimezone(),
        raw_item_count=len(rows),
    )
