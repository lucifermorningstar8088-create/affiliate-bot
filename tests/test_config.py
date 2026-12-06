from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings, parse_hhmm


def test_defaults_are_safe(tmp_path):
    settings = Settings(video_output_dir=str(tmp_path))
    assert settings.dry_run is True
    assert settings.database_mode == "supabase"
    assert settings.video_duration_seconds == 15
    assert (settings.video_width, settings.video_height) == (1080, 1920)
    assert settings.video_fps == 30
    assert settings.product_cooldown_days == 30
    assert settings.meta_graph_api_version == ""


def test_schedule_defaults():
    settings = Settings()
    assert settings.slot_times["morning"].strftime("%H:%M") == "08:00"
    assert settings.slot_times["afternoon"].strftime("%H:%M") == "13:00"
    assert settings.slot_times["evening"].strftime("%H:%M") == "19:30"
    assert settings.report_at.strftime("%H:%M") == "21:00"


def test_noon_alias_maps_to_afternoon(monkeypatch):
    monkeypatch.setenv("NOON_TIME", "14:15")
    settings = Settings()
    assert settings.slot_times["afternoon"].strftime("%H:%M") == "14:15"


def test_afternoon_wins_over_legacy_alias(monkeypatch):
    monkeypatch.setenv("NOON_TIME", "14:15")
    monkeypatch.setenv("AFTERNOON_TIME", "15:45")
    settings = Settings()
    assert settings.slot_times["afternoon"].strftime("%H:%M") == "15:45"


@pytest.mark.parametrize("value", ["24:00", "08:60", "0800", ""])
def test_invalid_times_rejected(value):
    with pytest.raises(ValueError):
        parse_hhmm(value)


def test_invalid_timezone_rejected():
    with pytest.raises(ValidationError):
        Settings(timezone="Mars/Olympus")


def test_invalid_graph_version_rejected():
    with pytest.raises(ValidationError):
        Settings(meta_graph_api_version="v23")


def test_odd_dimensions_rejected():
    with pytest.raises(ValidationError):
        Settings(video_width=1081)


def test_word_budget_order_enforced():
    with pytest.raises(ValidationError):
        Settings(script_min_words=40, script_max_words=30)


def test_secret_values_filters_short_strings():
    settings = Settings(
        supabase_service_role_key="x" * 40,
        telegram_bot_token="short",
        meta_access_token="",
    )
    secrets = settings.secret_values()
    assert "x" * 40 in secrets
    assert "short" not in secrets


def test_allowed_domains_parsed():
    settings = Settings(affiliate_allowed_domains="Meesho.com, meesho.me ,")
    assert settings.allowed_affiliate_domains == ("meesho.com", "meesho.me")


def test_fallback_voice_ids_parsed():
    settings = Settings(elevenlabs_fallback_voice_ids=" abc , def ,, ")
    assert settings.fallback_voice_ids == ("abc", "def")


def test_output_dir_default_is_created_path():
    settings = Settings(video_output_dir="")
    assert settings.video_output_dir.endswith("affiliate-bot")
