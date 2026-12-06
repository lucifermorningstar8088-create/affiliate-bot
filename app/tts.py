"""ElevenLabs voiceover generation with fallback voices."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.config import Settings
from app.media import media_duration
from app.retry import is_retryable_http, response_error_message, retry_call

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Voiceover:
    path: str
    duration: float
    voice_id: str
    provider: str


class TTSUnavailable(RuntimeError):
    pass


def synthesize_voiceover(
    text: str,
    output_path: str,
    settings: Settings,
    *,
    job_id: str = "",
) -> Voiceover | None:
    if settings.tts_provider == "disabled":
        return None
    if settings.tts_provider != "elevenlabs":
        raise TTSUnavailable(f"Unsupported TTS provider: {settings.tts_provider}")
    if not settings.elevenlabs_api_key:
        raise TTSUnavailable("ELEVENLABS_API_KEY is not configured")

    voices = [settings.elevenlabs_voice_id, *settings.fallback_voice_ids]
    voices = [voice for voice in voices if voice]
    if not voices:
        raise TTSUnavailable("ELEVENLABS_VOICE_ID and fallback voices are empty")

    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []

    for voice_id in voices:
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
        headers = {
            "xi-api-key": settings.elevenlabs_api_key,
            "Accept": "audio/mpeg",
            "Content-Type": "application/json",
            "User-Agent": settings.http_user_agent,
        }
        payload = {
            "text": text,
            "model_id": settings.elevenlabs_model_id,
            "voice_settings": {
                "stability": 0.45,
                "similarity_boost": 0.75,
                "style": 0.2,
                "use_speaker_boost": True,
            },
        }

        def _request(voice: str = voice_id, body: dict = payload) -> bytes:
            with httpx.Client(timeout=90) as client:
                response = client.post(
                    f"https://api.elevenlabs.io/v1/text-to-speech/{voice}",
                    headers=headers,
                    json=body,
                )
                if response.status_code >= 400:
                    message = response_error_message(response)
                    raise httpx.HTTPStatusError(
                        f"ElevenLabs {response.status_code}: {message}",
                        request=response.request,
                        response=response,
                    )
                content_type = response.headers.get("content-type", "")
                if "audio" not in content_type and not response.content.startswith(b"ID3"):
                    raise TTSUnavailable(
                        f"ElevenLabs returned {content_type or 'unknown content type'}"
                    )
                if len(response.content) < 2000:
                    raise TTSUnavailable("ElevenLabs returned an unexpectedly small audio file")
                return response.content

        try:
            audio = retry_call(
                _request,
                attempts=settings.max_retries,
                base_seconds=settings.retry_base_seconds,
                retry_on=is_retryable_http,
                description=f"ElevenLabs TTS (voice {voice_id[:8]}...)",
            )
            Path(output_path).write_bytes(audio)
            duration = media_duration(output_path, settings.ffprobe_bin)
            if duration < 1.0:
                raise TTSUnavailable(f"Voiceover is too short ({duration:.2f}s)")
            log.info(
                "Voiceover generated with voice %s (%.2fs, job %s)",
                voice_id[:8] + "...",
                duration,
                job_id or "n/a",
            )
            return Voiceover(
                path=output_path,
                duration=duration,
                voice_id=voice_id,
                provider="elevenlabs",
            )
        except Exception as exc:  # noqa: BLE001 - try the next configured voice
            errors.append(f"{voice_id[:8]}...: {exc}")
            log.warning("Voice %s failed: %s", voice_id[:8] + "...", exc)

    raise TTSUnavailable("All ElevenLabs voices failed: " + " | ".join(errors))
