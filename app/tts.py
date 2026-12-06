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
    api_keys = settings.elevenlabs_api_keys
    if not api_keys:
        raise TTSUnavailable("ELEVENLABS_API_KEY or ELEVENLAB_API_1..7 is not configured")

    voices = [settings.elevenlabs_voice_id, *settings.fallback_voice_ids]
    voices = [voice for voice in voices if voice]
    if not voices:
        raise TTSUnavailable("ELEVENLABS_VOICE_ID and fallback voices are empty")

    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []

    for key_index, api_key in enumerate(api_keys, start=1):
        for voice_id in voices:
            headers = {
                "xi-api-key": api_key,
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

            def _request(
                voice: str = voice_id,
                body: dict = payload,
                req_headers: dict[str, str] = headers,
            ) -> bytes:
                with httpx.Client(timeout=90) as client:
                    response = client.post(
                        f"https://api.elevenlabs.io/v1/text-to-speech/{voice}",
                        headers=req_headers,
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
                    description=f"ElevenLabs TTS (key #{key_index}, voice {voice_id[:8]}...)",
                )
                Path(output_path).write_bytes(audio)
                duration = media_duration(output_path, settings.ffprobe_bin)
                if duration < 1.0:
                    raise TTSUnavailable(f"Voiceover is too short ({duration:.2f}s)")
                log.info(
                    "Voiceover generated with key #%s, voice %s (%.2fs, job %s)",
                    key_index,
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
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code if exc.response is not None else 0
                errors.append(f"key#{key_index}/{voice_id[:8]}...: {exc}")
                log.warning("Key #%s voice %s failed: %s", key_index, voice_id[:8] + "...", exc)
                if status in {401, 402, 403, 429}:
                    break
            except Exception as exc:  # noqa: BLE001 - try the next configured voice/key
                errors.append(f"key#{key_index}/{voice_id[:8]}...: {exc}")
                log.warning("Key #%s voice %s failed: %s", key_index, voice_id[:8] + "...", exc)

    raise TTSUnavailable("All ElevenLabs keys/voices failed: " + " | ".join(errors))
