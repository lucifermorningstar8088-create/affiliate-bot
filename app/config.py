"""Runtime configuration.

All values come from environment variables (Render) or a local .env file.
Defaults keep the bot in dry-run mode and refuse to invent missing credentials.
"""

from __future__ import annotations

import tempfile
from datetime import time
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def parse_hhmm(value: str) -> time:
    """Parse HH:MM into a time object with a readable error."""
    text = value.strip()
    parts = text.split(":")
    if len(parts) != 2:
        raise ValueError(f"Expected HH:MM, got {value!r}")
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise ValueError(f"Expected HH:MM, got {value!r}") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Invalid time of day: {value!r}")
    return time(hour=hour, minute=minute)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Process
    app_env: Literal["development", "production", "test"] = "development"
    log_level: str = "INFO"
    timezone: str = "Asia/Kolkata"
    dry_run: bool = True
    database_mode: Literal["supabase", "memory"] = "supabase"
    worker_poll_seconds: int = Field(default=20, ge=5, le=300)

    # Schedule (Asia/Kolkata unless TIMEZONE is changed)
    morning_time: str = "08:00"
    afternoon_time: str = Field(
        default="13:00",
        validation_alias=AliasChoices("AFTERNOON_TIME", "NOON_TIME"),
    )
    evening_time: str = "19:30"
    report_time: str = "21:00"
    slot_catchup_minutes: int = Field(default=90, ge=5, le=720)
    report_catchup_minutes: int = Field(default=180, ge=5, le=720)

    # Supabase
    supabase_url: str = ""
    supabase_service_role_key: str = ""
    video_storage_bucket: str = "affiliate-videos"

    # Product feed
    product_feed_url: str = ""
    product_feed_bearer_token: str = ""
    product_feed_file: str = ""
    product_feed_format: Literal["auto", "json", "csv"] = "auto"
    product_feed_source: str = "authorized_feed"
    feed_timeout_seconds: float = Field(default=30, ge=5, le=120)
    feed_max_bytes: int = Field(default=10 * 1024 * 1024, ge=1024)

    # Affiliate compliance
    affiliate_disclosure: str = (
        "Affiliate disclosure: I may earn a commission if you buy through this link, "
        "at no extra cost to you."
    )
    affiliate_allowed_domains: str = (
        "meesho.com,meesho.me,meeshoapp.com,earnkaro.com"
    )

    # Selection
    min_product_score: float = Field(default=55, ge=0, le=100)
    min_rating: float = Field(default=3.8, ge=0, le=5)
    min_reviews: int = Field(default=20, ge=0)
    product_cooldown_days: int = Field(default=30, ge=1, le=365)
    category_diversity_days: int = Field(default=3, ge=1, le=30)
    require_verified_signals: bool = False
    max_candidates_to_try: int = Field(default=12, ge=1, le=50)

    # Script generation
    script_provider: Literal["template", "openai"] = "template"
    content_language: Literal["english", "hinglish"] = "hinglish"
    script_max_words: int = Field(default=38, ge=24, le=55)
    script_min_words: int = Field(default=24, ge=15, le=40)
    openai_api_key: str = ""
    openai_fallback_api_keys: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    openai_timeout_seconds: float = Field(default=45, ge=5, le=120)

    # Voiceover
    tts_provider: Literal["disabled", "elevenlabs"] = "disabled"
    elevenlabs_api_key: str = ""
    elevenlabs_fallback_api_keys: str = ""
    elevenlab_api_1: str = ""
    elevenlab_api_2: str = ""
    elevenlab_api_3: str = ""
    elevenlab_api_4: str = ""
    elevenlab_api_5: str = ""
    elevenlab_api_6: str = ""
    elevenlab_api_7: str = ""
    elevenlabs_voice_id: str = ""
    elevenlabs_fallback_voice_ids: str = ""
    elevenlabs_model_id: str = "eleven_multilingual_v2"
    allow_silent_video: bool = False

    # Video
    ffmpeg_bin: str = "ffmpeg"
    ffprobe_bin: str = "ffprobe"
    font_path: str = ""
    video_output_dir: str = ""
    video_width: int = Field(default=1080, ge=720, le=2160)
    video_height: int = Field(default=1920, ge=1280, le=3840)
    video_fps: int = Field(default=30, ge=24, le=60)
    video_duration_seconds: int = Field(default=15, ge=5, le=60)
    video_download_max_bytes: int = Field(default=20 * 1024 * 1024, ge=1024)
    music_path: str = ""
    music_volume_db: float = Field(default=-22, ge=-40, le=0)
    ffmpeg_timeout_seconds: int = Field(default=300, ge=30, le=1200)

    # Publishing platforms
    enable_youtube: bool = True
    enable_instagram: bool = True

    # YouTube
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_refresh_token: str = ""
    youtube_privacy_status: Literal["public", "unlisted", "private"] = "public"
    youtube_category_id: str = "22"
    youtube_made_for_kids: bool = False

    # Instagram / Meta
    meta_access_token: str = ""
    meta_ig_user_id: str = ""
    meta_graph_api_version: str = ""
    meta_publish_timeout_seconds: int = Field(default=600, ge=60, le=1800)

    # Telegram
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    alert_on_final_failure: bool = True

    # HTTP and retries
    http_timeout_seconds: float = Field(default=30, ge=5, le=120)
    http_user_agent: str = "affiliate-bot/1.0 (+https://github.com/lucifermorningstar8088-create/affiliate-bot)"
    max_retries: int = Field(default=4, ge=1, le=10)
    retry_base_seconds: float = Field(default=2, ge=0.5, le=60)

    # Jobs
    job_lock_seconds: int = Field(default=1800, ge=120, le=7200)
    max_job_attempts: int = Field(default=3, ge=1, le=10)
    job_retry_base_seconds: int = Field(default=120, ge=10, le=3600)
    job_retry_max_seconds: int = Field(default=1800, ge=60, le=86400)

    # Optional brand label in captions. Leave empty to avoid pretending to be a brand.
    brand_name: str = ""

    @field_validator("morning_time", "afternoon_time", "evening_time", "report_time")
    @classmethod
    def _valid_time(cls, value: str) -> str:
        parse_hhmm(value)
        return value

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown timezone: {value!r}") from exc
        return value

    @field_validator("log_level")
    @classmethod
    def _valid_log_level(cls, value: str) -> str:
        level = value.upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"Invalid log level: {value!r}")
        return level

    @field_validator("meta_graph_api_version")
    @classmethod
    def _valid_graph_version(cls, value: str) -> str:
        text = value.strip()
        if not text:
            return ""
        import re

        if not re.fullmatch(r"v\d{1,3}\.\d{1,2}", text):
            raise ValueError("META_GRAPH_API_VERSION must look like v23.0")
        return text

    @field_validator(
        "min_product_score",
        "min_rating",
        "music_volume_db",
        "retry_base_seconds",
        "product_cooldown_days",
        "category_diversity_days",
    )
    @classmethod
    def _finite_number(cls, value: float) -> float:
        import math

        if not math.isfinite(float(value)):
            raise ValueError("Value must be finite")
        return value

    @model_validator(mode="after")
    def _finalize(self) -> "Settings":
        if not self.video_output_dir:
            self.video_output_dir = str(Path(tempfile.gettempdir()) / "affiliate-bot")
        if self.script_min_words > self.script_max_words:
            raise ValueError("SCRIPT_MIN_WORDS cannot exceed SCRIPT_MAX_WORDS")
        if not (self.video_width % 2 == 0 and self.video_height % 2 == 0):
            raise ValueError("Video width and height must be even numbers")
        return self

    @property
    def slot_times(self) -> dict[str, time]:
        return {
            "morning": parse_hhmm(self.morning_time),
            "afternoon": parse_hhmm(self.afternoon_time),
            "evening": parse_hhmm(self.evening_time),
        }

    @property
    def report_at(self) -> time:
        return parse_hhmm(self.report_time)

    @property
    def allowed_affiliate_domains(self) -> tuple[str, ...]:
        raw = self.affiliate_allowed_domains.strip().lower()
        if not raw:
            return ()
        return tuple(part.strip() for part in raw.split(",") if part.strip())

    @property
    def fallback_voice_ids(self) -> tuple[str, ...]:
        raw = self.elevenlabs_fallback_voice_ids.strip()
        if not raw:
            return ()
        return tuple(part.strip() for part in raw.split(",") if part.strip())

    @property
    def elevenlabs_api_keys(self) -> tuple[str, ...]:
        """Ordered, deduplicated ElevenLabs API keys (primary + fallback/numbered)."""
        candidates: list[str] = [self.elevenlabs_api_key]
        if self.elevenlabs_fallback_api_keys.strip():
            candidates.extend(self.elevenlabs_fallback_api_keys.split(","))
        candidates.extend(
            [
                self.elevenlab_api_1,
                self.elevenlab_api_2,
                self.elevenlab_api_3,
                self.elevenlab_api_4,
                self.elevenlab_api_5,
                self.elevenlab_api_6,
                self.elevenlab_api_7,
            ]
        )
        seen: set[str] = set()
        ordered: list[str] = []
        for raw in candidates:
            key = raw.strip()
            if key and key not in seen:
                seen.add(key)
                ordered.append(key)
        return tuple(ordered)

    @property
    def openai_api_keys(self) -> tuple[str, ...]:
        candidates: list[str] = [self.openai_api_key]
        if self.openai_fallback_api_keys.strip():
            candidates.extend(self.openai_fallback_api_keys.split(","))
        seen: set[str] = set()
        ordered: list[str] = []
        for raw in candidates:
            key = raw.strip()
            if key and key not in seen:
                seen.add(key)
                ordered.append(key)
        return tuple(ordered)

    def secret_values(self) -> list[str]:
        """Values that must never appear in logs."""
        candidates = [
            self.supabase_service_role_key,
            self.product_feed_bearer_token,
            *self.elevenlabs_api_keys,
            *self.openai_api_keys,
            self.youtube_client_secret,
            self.youtube_refresh_token,
            self.meta_access_token,
            self.telegram_bot_token,
        ]
        return [value for value in candidates if value and len(value) >= 8]


settings = Settings()
