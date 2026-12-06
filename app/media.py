"""Media probing and file helpers."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
from pathlib import Path

from app.config import Settings

log = logging.getLogger(__name__)

IMAGE_MAGIC = (
    b"\xff\xd8\xff",  # JPEG
    b"\x89PNG\r\n\x1a\n",  # PNG
    b"RIFF",  # WebP (RIFF....WEBP)
    b"GIF8",
)

FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/seguisb.ttf",
)


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_size(path: str | Path) -> int:
    return os.path.getsize(path)


def looks_like_image(data: bytes) -> bool:
    return any(data.startswith(magic) for magic in IMAGE_MAGIC) or (
        data.startswith(b"RIFF") and data[8:12] == b"WEBP"
    )


def resolve_font(settings: Settings) -> str:
    if settings.font_path:
        if not Path(settings.font_path).is_file():
            raise FileNotFoundError(f"FONT_PATH does not exist: {settings.font_path}")
        return settings.font_path
    for candidate in FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    raise FileNotFoundError(
        "No usable bold font found. Set FONT_PATH to a .ttf file available in the container."
    )


def probe_media(path: str | Path, ffprobe_bin: str = "ffprobe") -> dict:
    result = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {result.stderr[-500:]}")
    return json.loads(result.stdout or "{}")


def media_duration(path: str | Path, ffprobe_bin: str = "ffprobe") -> float:
    payload = probe_media(path, ffprobe_bin)
    duration = payload.get("format", {}).get("duration")
    if duration is None:
        for stream in payload.get("streams", []):
            if stream.get("duration") not in (None, "N/A"):
                duration = stream["duration"]
                break
    if duration is None:
        raise RuntimeError(f"Could not determine duration for {path}")
    return float(duration)


def describe_video(path: str | Path, ffprobe_bin: str = "ffprobe") -> dict:
    payload = probe_media(path, ffprobe_bin)
    streams = payload.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None:
        raise RuntimeError("Rendered file has no video stream")
    numerator, _, denominator = str(video.get("avg_frame_rate", "0/1")).partition("/")
    fps = float(numerator) / float(denominator or 1) if float(denominator or 1) else 0.0
    return {
        "duration": float(payload.get("format", {}).get("duration", 0.0)),
        "width": int(video.get("width", 0)),
        "height": int(video.get("height", 0)),
        "fps": fps,
        "has_audio": audio is not None,
        "video_codec": video.get("codec_name"),
        "audio_codec": audio.get("codec_name") if audio else None,
        "pix_fmt": video.get("pix_fmt"),
    }


def require_success(result: subprocess.CompletedProcess, description: str) -> None:
    if result.returncode != 0:
        stderr = (result.stderr or b"")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        raise RuntimeError(f"{description} failed: {stderr[-1200:]}")
