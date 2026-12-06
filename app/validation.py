"""Preflight checks.

Nothing here changes state. Each check returns a level, a title and a message so
`python -m app.cli doctor` can print a readable report and exit non-zero on a
blocking problem.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from app.config import Settings
from app.feed import FeedError, load_feed
from app.media import resolve_font
from app.repository import Repository


@dataclass(slots=True)
class Check:
    name: str
    ok: bool
    message: str
    level: str = "error"  # error | warning | info

    def line(self) -> str:
        if self.ok:
            mark = "OK  "
        elif self.level == "warning":
            mark = "WARN"
        elif self.level == "info":
            mark = "INFO"
        else:
            mark = "FAIL"
        return f"[{mark}] {self.name}: {self.message}"

    @property
    def blocking(self) -> bool:
        return not self.ok and self.level == "error"


@dataclass(slots=True)
class Report:
    checks: list[Check] = field(default_factory=list)

    def add(self, check: Check) -> None:
        self.checks.append(check)

    @property
    def failed(self) -> list[Check]:
        return [check for check in self.checks if not check.ok and check.level == "error"]

    @property
    def warnings(self) -> list[Check]:
        return [check for check in self.checks if not check.ok and check.level == "warning"]

    def text(self) -> str:
        lines = [check.line() for check in self.checks]
        lines.append("")
        if self.failed:
            lines.append(f"{len(self.failed)} blocking problem(s).")
        else:
            lines.append("No blocking problems found.")
        if self.warnings:
            lines.append(f"{len(self.warnings)} warning(s).")
        return "\n".join(lines)


def _binary_ok(binary: str) -> tuple[bool, str]:
    resolved = shutil.which(binary)
    if not resolved:
        return False, f"{binary} not found on PATH"
    try:
        result = subprocess.run(
            [binary, "-version"], capture_output=True, text=True, timeout=30
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"{binary} could not run: {exc}"
    if result.returncode != 0:
        return False, f"{binary} exited with {result.returncode}"
    first = (result.stdout or "").splitlines()[0] if result.stdout else binary
    return True, first[:120]


def check_environment(settings: Settings) -> Report:
    report = Report()

    for name in ("ffmpeg_bin", "ffprobe_bin"):
        binary = getattr(settings, name)
        ok, message = _binary_ok(binary)
        report.add(Check(name, ok, message))

    try:
        font = resolve_font(settings)
        report.add(Check("font", True, font))
    except FileNotFoundError as exc:
        report.add(Check("font", False, str(exc)))

    output_dir = Path(settings.video_output_dir)
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=output_dir, delete=True):
            pass
        report.add(Check("video_output_dir", True, str(output_dir)))
    except Exception as exc:  # noqa: BLE001
        report.add(Check("video_output_dir", False, f"{output_dir}: {exc}"))

    if settings.video_duration_seconds != 15:
        report.add(
            Check(
                "video_duration",
                False,
                f"VIDEO_DURATION_SECONDS is {settings.video_duration_seconds}; the brief is 15",
                level="warning",
            )
        )
    else:
        report.add(Check("video_duration", True, "15 seconds"))
    if (settings.video_width, settings.video_height) != (1080, 1920):
        report.add(
            Check(
                "video_size",
                False,
                f"{settings.video_width}x{settings.video_height}; the brief is 1080x1920",
                level="warning",
            )
        )
    else:
        report.add(Check("video_size", True, "1080x1920"))
    if settings.video_fps != 30:
        report.add(
            Check(
                "video_fps",
                False,
                f"{settings.video_fps} fps; the brief is 30",
                level="warning",
            )
        )
    else:
        report.add(Check("video_fps", True, "30 fps"))

    return report


def check_credentials(settings: Settings) -> Report:
    report = Report()

    def require(name: str, value: str, hint: str) -> None:
        if value:
            report.add(Check(name, True, "set"))
        else:
            report.add(Check(name, False, f"missing. {hint}"))

    if settings.dry_run:
        report.add(
            Check(
                "DRY_RUN",
                False,
                "DRY_RUN is on. Nothing will be published. Set DRY_RUN=false to go live.",
                level="warning",
            )
        )
        require(
            "PRODUCT_FEED",
            settings.product_feed_url or settings.product_feed_file,
            "Set PRODUCT_FEED_URL or PRODUCT_FEED_FILE to run selection.",
        )
        return report

    require("SUPABASE_URL", settings.supabase_url, "Create a Supabase project.")
    require(
        "SUPABASE_SERVICE_ROLE_KEY",
        settings.supabase_service_role_key,
        "Use the service-role key, never the anon key.",
    )
    require(
        "PRODUCT_FEED",
        settings.product_feed_url or settings.product_feed_file,
        "The bot needs an authorized product feed with genuine affiliate URLs.",
    )
    if settings.database_mode == "memory":
        report.add(
            Check(
                "DATABASE_MODE",
                False,
                "memory mode loses state on restart and is not allowed live.",
            )
        )
    if settings.enable_youtube:
        require(
            "YOUTUBE OAuth",
            settings.youtube_refresh_token
            if settings.youtube_client_id and settings.youtube_client_secret
            else "",
            "Set YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET and YOUTUBE_REFRESH_TOKEN.",
        )
    if settings.enable_instagram:
        require(
            "META_ACCESS_TOKEN",
            settings.meta_access_token,
            "Instagram Reels publishing needs a long-lived Meta token.",
        )
        require("META_IG_USER_ID", settings.meta_ig_user_id, "Set the Instagram business user id.")
        require(
            "META_GRAPH_API_VERSION",
            settings.meta_graph_api_version,
            "Set a supported version such as v23.0.",
        )
    if settings.tts_provider == "disabled" and not settings.allow_silent_video:
        report.add(
            Check(
                "TTS",
                False,
                "TTS_PROVIDER is disabled and ALLOW_SILENT_VIDEO is false, so live slots will skip.",
            )
        )
    else:
        require(
            "ELEVENLABS_API_KEY",
            settings.elevenlabs_api_keys[0] if settings.elevenlabs_api_keys else "",
            "Set ELEVENLABS_API_KEY or ELEVENLAB_API_1..7.",
        )
        require(
            "ELEVENLABS_VOICE_ID",
            settings.elevenlabs_voice_id,
            "Set a voice id.",
        )
    require(
        "TELEGRAM",
        settings.telegram_bot_token if settings.telegram_chat_id else "",
        "Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID for the daily report.",
    )
    return report


def check_feed(settings: Settings) -> Report:
    report = Report()
    if not (settings.product_feed_url or settings.product_feed_file):
        report.add(
            Check(
                "product_feed",
                False,
                "No PRODUCT_FEED_URL or PRODUCT_FEED_FILE configured.",
                level="warning" if settings.dry_run else "error",
            )
        )
        return report
    try:
        feed = load_feed(settings)
    except FeedError as exc:
        report.add(Check("product_feed", False, f"feed could not be read: {exc}"))
        return report
    except Exception as exc:  # noqa: BLE001
        report.add(Check("product_feed", False, f"{type(exc).__name__}: {exc}"))
        return report

    samples = [product for product in feed.products if product.is_sample]
    message = (
        f"{len(feed.products)} usable product(s) from {feed.source or 'unknown source'}"
        f", {len(feed.rejected)} rejected"
    )
    if samples:
        message += f", {len(samples)} marked as sample data"
    if not feed.products:
        report.add(Check("product_feed", False, message))
    elif samples and len(samples) == len(feed.products) and not settings.dry_run:
        report.add(
            Check(
                "product_feed",
                False,
                message + ". All rows are samples and cannot be published live.",
            )
        )
    else:
        report.add(Check("product_feed", True, message))
    if feed.rejected:
        preview = "; ".join(
            f"{row.get('external_id', '?')}: {row.get('error', 'invalid')}"
            for row in feed.rejected[:3]
        )
        report.add(
            Check("feed_rejections", False, preview, level="warning")
        )
    return report


def check_database(settings: Settings, repo: Repository) -> Report:
    report = Report()
    try:
        status = repo.health()
    except Exception as exc:  # noqa: BLE001
        report.add(Check("database", False, f"{type(exc).__name__}: {exc}"))
        return report

    tables = status.get("tables") or {}
    functions = status.get("functions") or {}
    missing_tables = [name for name, present in tables.items() if not present]
    missing_functions = [name for name, present in functions.items() if not present]
    if missing_tables:
        report.add(
            Check(
                "database",
                False,
                "missing tables: "
                + ", ".join(missing_tables)
                + ". Apply supabase/schema.sql.",
            )
        )
    elif missing_functions:
        report.add(
            Check(
                "database",
                False,
                "missing RPCs: "
                + ", ".join(missing_functions)
                + ". Apply supabase/schema.sql.",
            )
        )
    else:
        count = len(tables) + len(functions)
        report.add(Check("database", True, f"{count} schema objects present"))
    return report


def run_doctor(settings: Settings, repo: Repository | None = None) -> Report:
    report = check_environment(settings)
    credentials = check_credentials(settings)
    report.checks.extend(credentials.checks)
    report.checks.extend(check_feed(settings).checks)

    if settings.database_mode == "supabase" and (
        settings.supabase_url and settings.supabase_service_role_key
    ):
        from app.repository import SupabaseRepository

        try:
            db = repo if isinstance(repo, SupabaseRepository) else SupabaseRepository(settings)
            report.checks.extend(check_database(settings, db).checks)
        except Exception as exc:  # noqa: BLE001
            report.add(Check("database", False, f"{type(exc).__name__}: {exc}"))
    elif settings.database_mode == "memory":
        report.add(
            Check(
                "database",
                False,
                "DATABASE_MODE=memory. State is lost on restart.",
                level="warning",
            )
        )
    else:
        report.add(
            Check(
                "database",
                False,
                "Supabase credentials are not set; schema was not checked.",
                level="warning" if settings.dry_run else "error",
            )
        )

    if settings.script_provider == "openai" and not settings.openai_api_key:
        report.add(
            Check(
                "script_provider",
                False,
                "SCRIPT_PROVIDER=openai without OPENAI_API_KEY; template fallback will be used.",
                level="warning",
            )
        )
    if not settings.elevenlabs_fallback_voice_ids and len(settings.elevenlabs_api_keys) <= 1:
        report.add(
            Check(
                "tts_fallback",
                False,
                "No ELEVENLABS_FALLBACK_VOICE_IDS set; a single voice failure will skip the slot.",
                level="warning",
            )
        )
    if os.name == "nt":
        report.add(
            Check(
                "platform",
                False,
                "Running on Windows locally. Render deploys a Linux container.",
                level="info",
            )
        )
    return report
