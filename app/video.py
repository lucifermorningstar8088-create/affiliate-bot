"""FFmpeg video renderer for 15-second vertical product creatives.

Output contract: MP4, H.264, 1080x1920, 30 fps, exactly 15 seconds, AAC audio.
The same file is reused for YouTube Shorts and Instagram Reels.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
from pathlib import Path

import httpx

from app.config import Settings
from app.content import short_title
from app.media import (
    describe_video,
    file_size,
    looks_like_image,
    require_success,
    resolve_font,
    sha256_file,
)
from app.models import Product, ScriptPlan, VideoResult
from app.tts import Voiceover

log = logging.getLogger(__name__)

TRANSITION_SECONDS = 0.4


class RenderError(RuntimeError):
    pass


def _escape_filter_path(path: str | Path) -> str:
    """Return a filter-safe relative filename.

    Render calls run with the work directory as CWD, so filter paths never
    contain a Windows drive letter or spaces.
    """
    name = Path(path).name
    if ":" in name or "'" in name:
        raise RenderError(f"Unsafe filter filename: {name}")
    return name


def _wrap(text: str, width: int) -> str:
    normalized = " ".join(text.replace("\n", " ").split())
    if not normalized:
        return ""
    return "\n".join(
        textwrap.wrap(normalized, width=width, break_long_words=False) or [normalized]
    )


def _download_image(
    url: str,
    destination: Path,
    settings: Settings,
    job_id: str,
) -> bool:
    headers = {"User-Agent": settings.http_user_agent, "Accept": "image/*"}
    try:
        with httpx.Client(
            timeout=settings.http_timeout_seconds,
            follow_redirects=True,
            headers=headers,
        ) as client:
            with client.stream("GET", url) as response:
                response.raise_for_status()
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > settings.video_download_max_bytes:
                        raise RenderError("image exceeded VIDEO_DOWNLOAD_MAX_BYTES")
                    chunks.append(chunk)
                data = b"".join(chunks)
        if len(data) < 1024:
            raise RenderError("image file is too small")
        if not looks_like_image(data):
            raise RenderError("response is not a supported image")
        destination.write_bytes(data)
        return True
    except Exception as exc:  # noqa: BLE001 - try the next image URL
        log.warning("Image download failed for job %s (%s): %s", job_id, url[:120], exc)
        return False


def _prepare_scene(
    source: Path,
    destination: Path,
    settings: Settings,
    timeout: int,
) -> None:
    width, height = settings.video_width, settings.video_height
    filter_complex = (
        f"[0:v]split=2[bg][fg];"
        f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},gblur=sigma=35,"
        f"eq=brightness=-0.12:saturation=0.95[bg2];"
        f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease[fg2];"
        f"[bg2][fg2]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p"
    )
    result = subprocess.run(
        [
            settings.ffmpeg_bin,
            "-y",
            "-i",
            str(source),
            "-filter_complex",
            filter_complex,
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(destination),
        ],
        capture_output=True,
        timeout=timeout,
    )
    require_success(result, "Scene preparation")


def _drawtext(
    *,
    text_file: Path,
    font: str,
    size: int,
    y: int,
    start: float,
    end: float,
    line_spacing: int = 12,
    box_alpha: float = 0.42,
) -> str:
    alpha = (
        f"'if(lt(t,{start}),0,min(1,(t-{start})/0.35))'"
    )
    return (
        f"drawtext=fontfile={_escape_filter_path(font)}:"
        f"textfile={_escape_filter_path(text_file)}:"
        f"fontcolor=white:fontsize={size}:line_spacing={line_spacing}:"
        f"borderw=5:bordercolor=black@0.72:"
        f"box=1:boxcolor=black@{box_alpha}:boxborderw=28:"
        f"x=(w-text_w)/2:y={y}:"
        f"alpha={alpha}:enable='between(t,{start},{end})'"
    )


def _scene_filter(index: int, duration: float, settings: Settings, motion: str) -> str:
    width, height = settings.video_width, settings.video_height
    zoom_width = int(width * 1.08)
    zoom_height = int(height * 1.08)
    if motion == "left":
        x_expr = f"(in_w-out_w)*min(t/{duration},1)"
        y_expr = "(in_h-out_h)/2"
    elif motion == "right":
        x_expr = f"(in_w-out_w)*(1-min(t/{duration},1))"
        y_expr = "(in_h-out_h)/2"
    else:
        x_expr = "(in_w-out_w)/2"
        y_expr = f"(in_h-out_h)*min(t/{duration},1)"
    return (
        f"[{index}:v]scale={zoom_width}:{zoom_height}:flags=lanczos,"
        f"crop={width}:{height}:x='{x_expr}':y='{y_expr}',"
        f"trim=duration={duration},setpts=PTS-STARTPTS,"
        f"fps={settings.video_fps},settb=AVTB,format=yuv420p[v{index}]"
    )


def _audio_filter(
    settings: Settings,
    *,
    voice_index: int | None,
    music_index: int | None,
    voice_duration: float | None,
    duration: float,
    silent_index: int | None,
    voice_speed: float,
) -> str:
    parts: list[str] = []
    labels: list[str] = []
    loudnorm = "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,apad,atrim=0:{duration},asetpts=N/SR/TB[aout]".format(
        duration=duration
    )

    if voice_index is not None:
        atempo = f"atempo={voice_speed:.4f}," if abs(voice_speed - 1.0) > 0.01 else ""
        parts.append(
            f"[{voice_index}:a]{atempo}aresample=48000,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"adelay=350|350,apad,atrim=0:{duration},asetpts=N/SR/TB[vo]"
        )
        labels.append("vo")

    if music_index is not None:
        parts.append(
            f"[{music_index}:a]aresample=48000,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"volume={settings.music_volume_db}dB,atrim=0:{duration},"
            f"asetpts=N/SR/TB[music]"
        )
        labels.append("music")

    if "vo" in labels and "music" in labels:
        parts.append("[vo]asplit=2[vo_sc][vo_mix]")
        parts.append(
            "[music][vo_sc]sidechaincompress="
            "threshold=0.02:ratio=6:attack=15:release=250[duck]"
        )
        parts.append(
            f"[duck][vo_mix]amix=inputs=2:duration=longest:dropout_transition=0,{loudnorm}"
        )
    elif "vo" in labels:
        parts.append(f"[vo]{loudnorm}")
    elif "music" in labels:
        parts.append(f"[music]{loudnorm}")
    elif silent_index is not None:
        parts.append(f"[{silent_index}:a]anull,atrim=0:{duration},asetpts=N/SR/TB[aout]")
    else:
        raise RenderError("No audio input available for the render")

    return ";".join(parts)


def render_video(
    product: Product,
    plan: ScriptPlan,
    slot: str,
    job_id: str,
    settings: Settings,
    *,
    voiceover: Voiceover | None = None,
    music_path: str | None = None,
    local_images: list[str] | None = None,
) -> VideoResult:
    output_dir = Path(settings.video_output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix=f"affbot-{job_id[:8]}-", dir=str(output_dir)))
    duration = float(settings.video_duration_seconds)
    output_path = output_dir / f"{job_id}.mp4"
    temp_output = output_dir / f"{job_id}.rendering.mp4"

    try:
        scene_sources: list[Path] = []
        if local_images:
            for index, image_path in enumerate(local_images[:3]):
                source = Path(image_path)
                if not source.is_file():
                    raise RenderError(f"Local image does not exist: {source}")
                copied = work_dir / f"source_{index}.img"
                shutil.copyfile(source, copied)
                scene_sources.append(copied)
        else:
            for index, url in enumerate(product.image_urls[:3]):
                candidate = work_dir / f"source_{index}.img"
                if _download_image(url, candidate, settings, job_id):
                    scene_sources.append(candidate)
        if not scene_sources:
            raise RenderError("None of the product images could be downloaded")

        scenes: list[Path] = []
        for index in range(3):
            source = scene_sources[index % len(scene_sources)]
            destination = work_dir / f"scene_{index}.jpg"
            try:
                _prepare_scene(source, destination, settings, settings.ffmpeg_timeout_seconds)
            except Exception as exc:
                if index == 0:
                    raise
                log.warning("Scene %s preparation failed, reusing scene 0: %s", index, exc)
                destination = scenes[0]
            scenes.append(destination)

        # Scene durations sum to 15 seconds after two 0.4s crossfades.
        d1 = round(duration * 0.28, 2)
        d2 = round(duration * 0.3067, 2)
        d3 = round(duration - d1 - d2 + 2 * TRANSITION_SECONDS, 2)
        offset1 = round(d1 - TRANSITION_SECONDS, 2)
        offset2 = round(offset1 + d2 - TRANSITION_SECONDS, 2)

        font = resolve_font(settings)
        font_local = work_dir / "font.ttf"
        shutil.copyfile(font, font_local)
        font = font_local.name
        hook_file = work_dir / "hook.txt"
        title_file = work_dir / "title.txt"
        benefit_file = work_dir / "benefit.txt"
        cta_file = work_dir / "cta.txt"
        hook_file.write_text(_wrap(plan.hook, 24), encoding="utf-8", newline="\n")
        title_file.write_text(
            _wrap(short_title(product.title, limit=72), 30), encoding="utf-8", newline="\n"
        )
        benefit_file.write_text(
            _wrap(plan.benefit[:1].upper() + plan.benefit[1:], 32),
            encoding="utf-8",
            newline="\n",
        )
        cta_file.write_text(_wrap(plan.cta, 38), encoding="utf-8", newline="\n")

        voice_speed = 1.0
        if voiceover and voiceover.duration > duration - 1.0:
            voice_speed = min(voiceover.duration / (duration - 1.8), 1.3)
            if voiceover.duration / voice_speed > duration - 0.6:
                raise RenderError(
                    f"Voiceover is too long for a {duration:.0f}s video "
                    f"({voiceover.duration:.1f}s even at {voice_speed:.2f}x)"
                )

        inputs: list[str] = []
        for scene, scene_duration in zip(scenes, (d1, d2, d3)):
            inputs.extend(
                [
                    "-loop",
                    "1",
                    "-framerate",
                    str(settings.video_fps),
                    "-t",
                    f"{scene_duration}",
                    "-i",
                    scene.name,
                ]
            )

        voice_index: int | None = None
        music_index: int | None = None
        silent_index: int | None = None
        if voiceover and Path(voiceover.path).is_file():
            voice_index = 3
            local_voice = work_dir / "voice.mp3"
            shutil.copyfile(voiceover.path, local_voice)
            inputs.extend(["-i", local_voice.name])

        use_music = bool(music_path and Path(music_path).is_file())
        if use_music:
            music_index = 4 if voice_index is not None else 3
            inputs.extend(["-stream_loop", "-1", "-i", str(music_path)])

        if voice_index is None and not use_music:
            silent_index = 3
            inputs.extend(
                ["-f", "lavfi", "-t", str(duration), "-i", "anullsrc=r=48000:cl=stereo"]
            )

        video_filters = [
            _scene_filter(0, d1, settings, "left"),
            _scene_filter(1, d2, settings, "right"),
            _scene_filter(2, d3, settings, "down"),
            f"[v0][v1]xfade=transition=fade:duration={TRANSITION_SECONDS}:offset={offset1},fps={settings.video_fps},settb=AVTB[x1]",
            f"[x1][v2]xfade=transition=fade:duration={TRANSITION_SECONDS}:offset={offset2}[x2]",
        ]

        s = settings.video_height / 1920.0
        overlays = [
            f"drawbox=x=0:y=0:w=iw:h={round(250 * s)}:color=black@0.24:t=fill",
            f"drawbox=x=0:y=ih-{round(340 * s)}:w=iw:h={round(340 * s)}:color=black@0.28:t=fill",
            _drawtext(
                text_file=hook_file,
                font=font,
                size=round(74 * s),
                y=round(300 * s),
                start=0.45,
                end=round(offset1 - 0.3, 2),
                line_spacing=round(14 * s),
            ),
            _drawtext(
                text_file=title_file,
                font=font,
                size=round(54 * s),
                y=round(1160 * s),
                start=round(offset1 + 0.35, 2),
                end=round(offset2 - 0.2, 2),
                line_spacing=round(12 * s),
            ),
            _drawtext(
                text_file=benefit_file,
                font=font,
                size=round(50 * s),
                y=round(430 * s),
                start=round(offset2 + 0.4, 2),
                end=round(duration - 2.3, 2),
                line_spacing=round(14 * s),
            ),
            _drawtext(
                text_file=cta_file,
                font=font,
                size=round(42 * s),
                y=round(1430 * s),
                start=round(max(offset2 + 3.0, duration - 3.4), 2),
                end=round(duration - 0.15, 2),
                line_spacing=round(10 * s),
                box_alpha=0.55,
            ),
        ]
        video_filters.append("[x2]" + ",".join(overlays) + ",format=yuv420p[vout]")

        audio_filter = _audio_filter(
            settings,
            voice_index=voice_index,
            music_index=music_index,
            voice_duration=voiceover.duration if voiceover else None,
            duration=duration,
            silent_index=silent_index,
            voice_speed=voice_speed,
        )

        filter_complex = ";".join(video_filters) + ";" + audio_filter

        command = [
            settings.ffmpeg_bin,
            "-y",
            *inputs,
            "-filter_threads",
            "1",
            "-filter_complex_threads",
            "1",
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-t",
            str(duration),
            "-r",
            str(settings.video_fps),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-threads",
            "1",
            "-x264-params",
            "rc-lookahead=0:ref=1:bframes=0",
            "-crf",
            "22",
            "-profile:v",
            "high",
            "-level",
            "4.2",
            "-pix_fmt",
            "yuv420p",
            "-g",
            str(settings.video_fps * 2),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-movflags",
            "+faststart",
            "-map_metadata",
            "-1",
            str(temp_output),
        ]

        log.info("Rendering job %s (%s, voice=%s, music=%s)", job_id, slot, bool(voiceover), use_music)
        result = subprocess.run(
            command,
            capture_output=True,
            timeout=settings.ffmpeg_timeout_seconds,
            cwd=str(work_dir),
        )
        require_success(result, "FFmpeg render")
        if not temp_output.is_file() or file_size(temp_output) < 10_000:
            raise RenderError("FFmpeg produced an empty or tiny file")

        os.replace(temp_output, output_path)
        details = describe_video(output_path, settings.ffprobe_bin)
        if details["width"] != settings.video_width or details["height"] != settings.video_height:
            raise RenderError(
                f"Unexpected resolution {details['width']}x{details['height']}"
            )
        if abs(details["duration"] - duration) > 0.2:
            raise RenderError(f"Unexpected duration {details['duration']:.3f}s")
        if abs(details["fps"] - settings.video_fps) > 0.5:
            raise RenderError(f"Unexpected frame rate {details['fps']:.3f}")
        if not details["has_audio"]:
            raise RenderError("Rendered video has no audio stream")

        log.info(
            "Rendered job %s: %.2fs, %sx%s, %.1ffps, %.1f MB",
            job_id,
            details["duration"],
            details["width"],
            details["height"],
            details["fps"],
            file_size(output_path) / (1024 * 1024),
        )
        return VideoResult(
            path=str(output_path),
            duration=details["duration"],
            width=details["width"],
            height=details["height"],
            fps=details["fps"],
            has_audio=details["has_audio"],
            size_bytes=file_size(output_path),
            checksum=sha256_file(output_path),
        )
    finally:
        if temp_output.exists():
            temp_output.unlink(missing_ok=True)
        shutil.rmtree(work_dir, ignore_errors=True)


def render_placeholder_image(path: Path, title: str, settings: Settings) -> None:
    """Create a neutral test image for local dry-run demos."""
    font = resolve_font(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    local_font = path.parent / "demo-font.ttf"
    if not local_font.exists():
        shutil.copyfile(font, local_font)
    safe_title = re.sub(r"[^A-Za-z0-9 ,.-]", "", title)[:60] or "Product"
    text_file = path.with_suffix(".txt")
    text_file.write_text(
        textwrap.fill(safe_title, width=24), encoding="utf-8", newline="\n"
    )
    filter_complex = (
        f"color=c=0x1f2937:s={settings.video_width}x{settings.video_height}:d=1[bg];"
        f"[bg]drawtext=fontfile={local_font.name}:"
        f"textfile={text_file.name}:fontcolor=white:fontsize=90:"
        f"line_spacing=20:x=(w-text_w)/2:y=(h-text_h)/2[out]"
    )
    result = subprocess.run(
        [
            settings.ffmpeg_bin,
            "-y",
            "-filter_complex",
            filter_complex,
            "-map",
            "[out]",
            "-frames:v",
            "1",
            path.name,
        ],
        capture_output=True,
        timeout=60,
        cwd=str(path.parent),
    )
    text_file.unlink(missing_ok=True)
    require_success(result, "Placeholder image render")
