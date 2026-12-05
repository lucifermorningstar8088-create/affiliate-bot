import os, subprocess, tempfile
from pathlib import Path
import httpx
from app.config import settings
from app.models import Product
from app.content import make_script

def _tts(script: str, path: str) -> bool:
    if settings.tts_provider.lower() != "elevenlabs":
        return False
    if not settings.elevenlabs_api_key or not settings.elevenlabs_voice_id:
        raise RuntimeError("ElevenLabs TTS is selected but API key/voice ID is missing.")
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{settings.elevenlabs_voice_id}"
    response = httpx.post(url, headers={"xi-api-key": settings.elevenlabs_api_key, "Accept": "audio/mpeg", "Content-Type": "application/json"}, json={
        "text": script,
        "model_id": "eleven_multilingual_v2",
        "voice_settings": {"stability": 0.45, "similarity_boost": 0.75, "style": 0.25, "use_speaker_boost": True},
    }, timeout=60)
    response.raise_for_status()
    Path(path).write_bytes(response.content)
    return True

def _filter_text(value: str) -> str:
    # FFmpeg drawtext textfile avoids escaping arbitrary product titles in filter strings.
    return value.replace("\\", "\\\\").replace("'", "\\'")

def create_video(product: Product, slot: str) -> str:
    """Render one vertical 15-second product creative from a feed image and optional TTS."""
    Path(settings.video_output_dir).mkdir(parents=True, exist_ok=True)
    safe_id = "".join(c for c in product.external_id if c.isalnum() or c in "-_")[:80] or "product"
    output = str(Path(settings.video_output_dir) / f"{safe_id}_{slot}.mp4")
    image_url = str(product.image_urls[0])
    image_path = tempfile.mktemp(suffix=".jpg")
    audio_path = tempfile.mktemp(suffix=".mp3")
    title_path = tempfile.mktemp(suffix=".txt")
    cta_path = tempfile.mktemp(suffix=".txt")
    with httpx.Client(timeout=30, follow_redirects=True) as client:
        r = client.get(image_url)
        r.raise_for_status()
        if "image" not in r.headers.get("content-type", ""):
            raise ValueError("Feed image URL did not return an image.")
        Path(image_path).write_bytes(r.content)
    Path(title_path).write_text(product.title[:75], encoding="utf-8")
    Path(cta_path).write_text("PRODUCT LINK IN CAPTION", encoding="utf-8")
    has_audio = _tts(make_script(product, slot), audio_path)
    if not has_audio and not settings.dry_run:
        raise RuntimeError("Live publishing blocked: configure ElevenLabs TTS so videos are not uploaded silently.")
    base = f"scale={settings.video_width}:{settings.video_height}:force_original_aspect_ratio=increase,crop={settings.video_width}:{settings.video_height},zoompan=z='min(zoom+0.0008,1.12)':d={settings.video_duration_seconds*settings.video_fps}:s={settings.video_width}x{settings.video_height}:fps={settings.video_fps},setsar=1"
    font = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    vf = base + f",drawtext=fontfile={font}:textfile={title_path}:fontcolor=white:fontsize=54:line_spacing=10:box=1:boxcolor=black@0.55:boxborderw=28:x=(w-text_w)/2:y=h*0.12,drawtext=fontfile={font}:textfile={cta_path}:fontcolor=white:fontsize=42:box=1:boxcolor=black@0.65:boxborderw=24:x=(w-text_w)/2:y=h*0.82"
    cmd = [settings.ffmpeg_bin, "-y", "-loop", "1", "-i", image_path]
    if has_audio:
        cmd += ["-i", audio_path]
    cmd += ["-t", str(settings.video_duration_seconds), "-vf", vf, "-r", str(settings.video_fps), "-pix_fmt", "yuv420p", "-c:v", "libx264", "-movflags", "+faststart"]
    if has_audio:
        cmd += ["-af", "apad,atrim=duration=15", "-c:a", "aac", "-b:a", "128k", "-shortest"]
    else:
        cmd += ["-an"]
    cmd += [output]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=180)
    finally:
        for p in (image_path, audio_path, title_path, cta_path):
            try: os.remove(p)
            except OSError: pass
    return output
