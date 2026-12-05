import os, subprocess, tempfile
from pathlib import Path
from app.config import settings
from app.models import Product
from app.content import make_script

def create_video(product: Product, slot: str) -> str:
    """Create a 15s vertical MP4 from a product image using FFmpeg.
    A production TTS/creative adapter can replace the silent base track.
    """
    Path(settings.video_output_dir).mkdir(parents=True, exist_ok=True)
    output = str(Path(settings.video_output_dir) / f"{product.external_id}_{slot}.mp4")
    image_url = str(product.image_urls[0])
    # Download image from authorized feed/CDN only.
    import httpx
    image_path = tempfile.mktemp(suffix=".jpg")
    with httpx.Client(timeout=30, follow_redirects=True) as client:
        r = client.get(image_url)
        r.raise_for_status()
        if "image" not in r.headers.get("content-type", ""):
            raise ValueError("Feed image URL did not return an image.")
        with open(image_path, "wb") as f:
            f.write(r.content)
    # Fit image to vertical canvas, gently zoom; no unverified feature claims.
    vf = f"scale={settings.video_width}:{settings.video_height}:force_original_aspect_ratio=increase,crop={settings.video_width}:{settings.video_height},zoompan=z='min(zoom+0.0008,1.12)':d={settings.video_duration_seconds*settings.video_fps}:s={settings.video_width}x{settings.video_height}:fps={settings.video_fps},setsar=1"
    cmd = [settings.ffmpeg_bin, "-y", "-loop", "1", "-i", image_path, "-t", str(settings.video_duration_seconds), "-vf", vf, "-r", str(settings.video_fps), "-pix_fmt", "yuv420p", "-c:v", "libx264", "-movflags", "+faststart", "-an", output]
    subprocess.run(cmd, check=True, capture_output=True, timeout=180)
    try: os.remove(image_path)
    except OSError: pass
    return output
