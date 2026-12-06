from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app import tts
from app.config import Settings
from app.validation import run_doctor


def test_elevenlabs_api_keys_collects_numbered_and_dedupes(monkeypatch):
    monkeypatch.setenv("ELEVENLAB_API_1", "sk_key_one_123456")
    monkeypatch.setenv("ELEVENLAB_API_2", "sk_key_two_123456")
    monkeypatch.setenv("ELEVENLAB_API_7", "sk_key_seven_1234")
    settings = Settings(
        elevenlabs_api_key="sk_key_one_123456",
        elevenlabs_fallback_api_keys="sk_key_extra_1234, sk_key_two_123456",
    )
    assert settings.elevenlabs_api_keys == (
        "sk_key_one_123456",
        "sk_key_extra_1234",
        "sk_key_two_123456",
        "sk_key_seven_1234",
    )
    secrets = settings.secret_values()
    assert "sk_key_seven_1234" in secrets


def test_synthesize_voiceover_falls_back_across_api_keys(tmp_path: Path, monkeypatch):
    seen_keys: list[tuple[str, str]] = []
    fake_mp3 = b"ID3" + (b"\x00" * 3000)

    def handler(request: httpx.Request) -> httpx.Response:
        api_key = request.headers.get("xi-api-key", "")
        voice = request.url.path.rsplit("/", 1)[-1]
        seen_keys.append((api_key, voice))
        if api_key == "key-one-12345678":
            return httpx.Response(401, json={"detail": {"message": "quota exceeded"}})
        return httpx.Response(200, headers={"content-type": "audio/mpeg"}, content=fake_mp3)

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    class _MockClient(httpx.Client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(tts.httpx, "Client", _MockClient)
    monkeypatch.setattr(tts, "media_duration", lambda _path, _bin: 12.5)

    settings = Settings(
        tts_provider="elevenlabs",
        elevenlab_api_1="key-one-12345678",
        elevenlab_api_2="key-two-12345678",
        elevenlabs_voice_id="voice-primary",
        elevenlabs_fallback_voice_ids="voice-backup",
        max_retries=1,
    )
    out = tmp_path / "vo.mp3"
    result = tts.synthesize_voiceover("hello world", str(out), settings, job_id="job-1")
    assert result is not None
    assert result.voice_id == "voice-primary"
    assert result.duration == 12.5
    assert out.read_bytes() == fake_mp3
    # 401 on key-one should skip voice-backup on key-one and jump straight to key-two.
    assert seen_keys == [
        ("key-one-12345678", "voice-primary"),
        ("key-two-12345678", "voice-primary"),
    ]
    assert httpx.Client is _MockClient
    monkeypatch.setattr(tts.httpx, "Client", real_client)


def test_doctor_accepts_numbered_elevenlabs_keys(monkeypatch):
    monkeypatch.setenv("ELEVENLAB_API_1", "key-one-12345678")
    monkeypatch.setenv("ELEVENLAB_API_2", "key-two-12345678")
    settings = Settings(
        dry_run=False,
        database_mode="memory",
        product_feed_url="sample://",
        tts_provider="elevenlabs",
        elevenlabs_voice_id="voice-primary",
    )
    report = run_doctor(settings)
    failed_names = {check.name for check in report.failed}
    warning_names = {check.name for check in report.warnings}
    assert "ELEVENLABS_API_KEY" not in failed_names
    assert "tts_fallback" not in warning_names
