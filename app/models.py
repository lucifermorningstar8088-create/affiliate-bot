"""Domain models shared by the feed, research, pipeline and publishers."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Slot(StrEnum):
    MORNING = "morning"
    AFTERNOON = "afternoon"
    EVENING = "evening"
    REPORT = "report"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    SKIPPED = "skipped"
    FAILED = "failed"


class PublicationStatus(StrEnum):
    PENDING = "pending"
    PUBLISHED = "published"
    FAILED = "failed"
    SKIPPED = "skipped"
    DRY_RUN = "dry_run"


def _is_https_url(value: str) -> bool:
    from urllib.parse import urlparse

    parsed = urlparse(value)
    return parsed.scheme == "https" and bool(parsed.netloc)


class Product(BaseModel):
    """A product as supplied by an authorized feed.

    Unknown signals stay ``None``. They are never converted to zero or guessed.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    external_id: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=3, max_length=500)
    url: str
    affiliate_url: str
    image_urls: list[str] = Field(min_length=1, max_length=6)
    price: float = Field(gt=0, le=10_000_000)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    rating: float | None = Field(default=None, ge=0, le=5)
    review_count: int | None = Field(default=None, ge=0)
    category: str = Field(default="general", max_length=120)
    tags: list[str] = Field(default_factory=list, max_length=30)
    description: str = Field(default="", max_length=4000)
    available: bool = True
    demand_score: float | None = Field(default=None, ge=0)
    trend_score: float | None = Field(default=None, ge=0)
    competition_score: float | None = Field(default=None, ge=0)
    commission_rate: float | None = Field(default=None, ge=0)
    signal_sources: dict[str, str] = Field(default_factory=dict)
    observed_at: datetime | None = None
    source: str = Field(default="unknown", max_length=200)
    is_sample: bool = False
    raw: dict[str, Any] = Field(default_factory=dict)

    @field_validator("url", "affiliate_url")
    @classmethod
    def _require_https(cls, value: str) -> str:
        if not _is_https_url(value):
            raise ValueError("must be an https URL")
        return value

    @field_validator("image_urls")
    @classmethod
    def _validate_images(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            if not _is_https_url(value):
                raise ValueError("image URLs must use https")
            if value not in cleaned:
                cleaned.append(value)
        if not cleaned:
            raise ValueError("at least one image is required")
        return cleaned

    @field_validator("demand_score", "trend_score", "competition_score", mode="before")
    @classmethod
    def _normalize_signal(cls, value: Any) -> float | None:
        if value is None or value == "":
            return None
        number = float(value)
        if number > 1:
            number = number / 100.0
        if number < 0:
            raise ValueError("signal score cannot be negative")
        return min(number, 1.0)

    @field_validator("commission_rate", mode="before")
    @classmethod
    def _normalize_commission(cls, value: Any) -> float | None:
        if value is None or value == "":
            return None
        number = float(value)
        if number > 1:
            number = number / 100.0
        if number < 0:
            raise ValueError("commission rate cannot be negative")
        return min(number, 1.0)

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            tag = value.strip().lower().replace("_", "-")
            if tag and tag not in cleaned:
                cleaned.append(tag)
        return cleaned

    @model_validator(mode="after")
    def _trim_description(self) -> "Product":
        self.description = " ".join(self.description.split())
        return self

    def content_hash(self) -> str:
        payload = {
            "title": self.title,
            "url": self.url,
            "affiliate_url": self.affiliate_url,
            "image_urls": self.image_urls,
            "price": self.price,
            "currency": self.currency,
            "rating": self.rating,
            "review_count": self.review_count,
            "category": self.category,
            "tags": self.tags,
            "available": self.available,
            "demand_score": self.demand_score,
            "trend_score": self.trend_score,
            "competition_score": self.competition_score,
            "commission_rate": self.commission_rate,
        }
        encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def signal_is_verified(self, name: str) -> bool:
        value = getattr(self, f"{name}_score", None)
        return value is not None and bool(self.signal_sources.get(name))


@dataclass(slots=True)
class Candidate:
    product: Product
    score: float
    components: dict[str, float]
    reasons: list[str]
    warnings: list[str]
    use_cases: dict[str, float]
    category_usage: int = 0
    eligible: bool = True
    blockers: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ScriptPlan:
    hook: str
    body: str
    cta: str
    benefit: str
    variant: str
    provider: str
    language: str
    voice_text: str = ""

    @property
    def text(self) -> str:
        parts = [self.hook.strip(), self.body.strip(), self.cta.strip()]
        return " ".join(part for part in parts if part)

    @property
    def spoken_text(self) -> str:
        return self.voice_text.strip() or self.text

    @property
    def word_count(self) -> int:
        return len(self.text.split())


@dataclass(slots=True)
class Job:
    id: str
    run_date: date
    slot: str
    status: str
    attempts: int
    detail: dict[str, Any] = field(default_factory=dict)
    last_error: str = ""


@dataclass(slots=True)
class Promotion:
    id: str
    job_id: str
    external_id: str
    run_date: date
    slot: str
    status: str
    score: float
    category: str = ""
    script: str = ""
    caption: str = ""
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class VideoAsset:
    job_id: str
    storage_path: str
    public_url: str
    duration: float
    width: int
    height: int
    fps: float
    size_bytes: int
    checksum: str


@dataclass(slots=True)
class Publication:
    platform: str
    status: str
    post_id: str = ""
    permalink: str = ""
    error: str = ""
    attempt_count: int = 0


@dataclass(slots=True)
class VideoResult:
    path: str
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    size_bytes: int
    checksum: str
