"""Command line entry point.

Run `python -m app.cli --help` for the list. The scheduler command is what Render
runs; the rest are local checks and dry-run helpers.
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app.config import Settings
from app.logging_setup import setup_logging
from app.pipeline import run_slot
from app.reporting import send_daily_report
from app.repository import InMemoryRepository, Repository, make_repository
from app.telegram import TelegramClient
from app.validation import run_doctor

log = logging.getLogger("app.cli")


def _repo(settings: Settings) -> Repository:
    return make_repository(settings)


def _local_today(settings: Settings) -> date:
    return datetime.now(timezone.utc).astimezone(ZoneInfo(settings.timezone)).date()


def cmd_doctor(args: argparse.Namespace, settings: Settings) -> int:
    repo: Repository | None = None
    if settings.database_mode == "supabase" and args.connect:
        repo = _repo(settings)
    report = run_doctor(settings, repo)
    print(report.text())
    return 1 if report.failed else 0


def cmd_validate_db(args: argparse.Namespace, settings: Settings) -> int:
    repo = _repo(settings)
    status = repo.health()
    tables = status.get("tables") or {}
    functions = status.get("functions") or {}
    missing = [name for name, ok in {**tables, **functions}.items() if not ok]
    for name, ok in tables.items():
        print(f"[{'OK  ' if ok else 'MISS'}] table {name}")
    for name, ok in functions.items():
        print(f"[{'OK  ' if ok else 'MISS'}] function {name}")
    if missing:
        print(f"\n{len(missing)} object(s) missing. Apply supabase/schema.sql.")
        return 1
    print("\nSchema looks complete.")
    return 0


def cmd_feed(args: argparse.Namespace, settings: Settings) -> int:
    from app.feed import FeedError, load_feed

    try:
        feed = load_feed(settings)
    except FeedError as exc:
        print(f"Feed error: {exc}")
        return 1
    print(f"Source: {feed.source}")
    print(f"Usable products: {len(feed.products)}")
    print(f"Rejected rows: {len(feed.rejected)}")
    for product in feed.products[: args.limit]:
        print(
            f"- {product.external_id} | {product.title[:70]} | Rs {product.price:,.0f} "
            f"| rating {product.rating if product.rating is not None else 'unknown'} "
            f"| sample={product.is_sample}"
        )
    if feed.rejected:
        print("\nRejected:")
        for row in feed.rejected[:10]:
            print(f"- {row.get('external_id', '?')}: {row.get('error', 'invalid')}")
    return 0 if feed.products else 1


def cmd_preview(args: argparse.Namespace, settings: Settings) -> int:
    from app.feed import FeedError, load_feed
    from app.research import rank_products

    try:
        feed = load_feed(settings)
    except FeedError as exc:
        print(f"Feed error: {exc}")
        return 1
    if not feed.products:
        print("Feed returned no usable products.")
        return 1
    ranking = rank_products(
        feed.products,
        args.slot,
        run_date=_local_today(settings),
        category_usage={},
        settings=settings,
        live=not settings.dry_run,
    )
    print(f"Slot {args.slot}: {len(ranking.candidates)} eligible of {ranking.evaluated}")
    if not ranking.candidates:
        print(f"Rejections: {ranking.rejection_summary()}")
        return 1
    for index, candidate in enumerate(ranking.candidates[: args.limit], start=1):
        product = candidate.product
        print(f"\n{index}. {product.title[:80]}")
        print(f"   id       {product.external_id}")
        print(f"   score    {candidate.score:.2f}")
        print(f"   price    Rs {product.price:,.0f}")
        print(f"   rating   {product.rating if product.rating is not None else 'unknown'}")
        print(f"   reasons  {'; '.join(candidate.reasons[:6])}")
        if candidate.warnings:
            print(f"   unknown  {'; '.join(candidate.warnings)}")
    return 0


def cmd_run_slot(args: argparse.Namespace, settings: Settings) -> int:
    repo = _repo(settings)
    run_date = date.fromisoformat(args.date) if args.date else _local_today(settings)
    outcome = run_slot(
        settings,
        repo,
        args.slot,
        run_date=run_date,
        worker_id=f"cli:{args.slot}",
        local_images=args.images or None,
        local_music=args.music or None,
        telegram=TelegramClient(settings),
    )
    print(f"{outcome.status}: {outcome.reason or outcome.external_id}")
    if outcome.video_path:
        print(f"video: {outcome.video_path}")
    for platform, result in outcome.publications.items():
        print(f"{platform}: {result.get('status')} {result.get('permalink', '')}".strip())
    return 0 if outcome.status in {"published", "dry_run", "skipped"} else 1


def cmd_run_scheduler(args: argparse.Namespace, settings: Settings) -> int:
    from app.worker import Scheduler

    Scheduler(settings).run_forever()
    return 0


def cmd_report(args: argparse.Namespace, settings: Settings) -> int:
    repo = _repo(settings)
    run_date = date.fromisoformat(args.date) if args.date else _local_today(settings)
    result = send_daily_report(
        settings=settings,
        repo=repo,
        run_date=run_date,
        telegram=TelegramClient(settings),
    )
    print(result)
    return 0 if result.get("status") in {"sent", "skipped"} else 1


def cmd_smoke_render(args: argparse.Namespace, settings: Settings) -> int:
    """Render a full 15s video from sample data with a synthetic voice track."""
    from app.content import generate_script
    from app.feed import load_feed
    from app.video import render_placeholder_image, render_video
    from app.tts import Voiceover

    smoke = Settings(
        dry_run=True,
        database_mode="memory",
        tts_provider="disabled",
        product_feed_url="sample://",
    )
    feed = load_feed(smoke)
    if not feed.products:
        print("Sample feed is missing or invalid.")
        return 1
    product = feed.products[0]
    plan = generate_script(
        product,
        args.slot,
        _local_today(settings),
        [],
        smoke,
        nonce="smoke",
    )
    work = Path(tempfile.mkdtemp(prefix="affbot-smoke-"))
    images: list[str] = []
    for index in range(3):
        image_path = work / f"scene_{index}.jpg"
        render_placeholder_image(image_path, f"Smoke Scene {index + 1}", smoke)
        images.append(str(image_path))

    tone = work / "tone.mp3"
    subprocess.run(
        [
            smoke.ffmpeg_bin,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:duration=13",
            "-c:a",
            "libmp3lame",
            str(tone),
        ],
        check=True,
        capture_output=True,
    )
    voiceover = Voiceover(path=str(tone), duration=13.0, voice_id="smoke", provider="smoke")
    result = render_video(
        product,
        plan,
        args.slot,
        "smoke-render",
        smoke,
        voiceover=voiceover,
        local_images=images,
    )
    print(
        f"Rendered {result.path}\n"
        f"duration={result.duration:.3f}s size={result.width}x{result.height} "
        f"fps={result.fps:.2f} audio={result.has_audio} bytes={result.size_bytes}"
    )
    if args.keep:
        print(f"Work directory kept: {work}")
    else:
        import shutil

        shutil.rmtree(work, ignore_errors=True)
    ok = (
        abs(result.duration - 15.0) <= 0.2
        and (result.width, result.height) == (1080, 1920)
        and abs(result.fps - 30) <= 0.5
        and result.has_audio
    )
    return 0 if ok else 1


def cmd_selftest(args: argparse.Namespace, settings: Settings) -> int:
    """Selection, duplicate prevention and caption checks with no external calls."""
    from app.content import generate_script, make_caption
    from app.feed import load_feed
    from app.repository import ProductBlocked
    from app.research import rank_products

    smoke = Settings(
        dry_run=True,
        database_mode="memory",
        tts_provider="disabled",
        product_feed_url="sample://",
        min_product_score=40,
    )
    feed = load_feed(smoke)
    if not feed.products:
        print("Sample feed is missing or invalid.")
        return 1
    repo = InMemoryRepository(smoke)
    repo.upsert_products(feed.products)
    run_date = _local_today(settings)
    ranking = rank_products(
        feed.products,
        "morning",
        run_date=run_date,
        category_usage={},
        settings=smoke,
        live=False,
    )
    if not ranking.candidates:
        print(f"No candidates: {ranking.rejection_summary()}")
        return 1
    print(f"selection: {len(ranking.candidates)} eligible")
    job = repo.claim_job(run_date, "morning", "selftest")
    if job is None:
        print("Could not claim a job in memory mode.")
        return 1
    first = ranking.candidates[0]
    reserved = repo.start_promotion(job.id, first, run_date, "morning")
    if reserved.external_id != first.product.external_id:
        print("reservation: FAILED (wrong product)")
        return 1
    print("reservation: ok")

    second_job = repo.claim_job(run_date, "afternoon", "selftest")
    if second_job is None:
        print("Could not claim a second job in memory mode.")
        return 1
    try:
        repo.start_promotion(second_job.id, first, run_date, "afternoon")
    except ProductBlocked:
        print("same-day duplicate block: ok")
    else:
        print("same-day duplicate block: FAILED (second product promotion allowed)")
        return 1

    third_job = repo.claim_job(run_date, "evening", "selftest")
    if third_job is None:
        print("Could not claim a third job in memory mode.")
        return 1
    repo.finish_job(second_job.id, "skipped", {"reason": "selftest"})
    try:
        repo.start_promotion(third_job.id, first, run_date, "evening")
    except ProductBlocked:
        print("cooldown block on a new job: ok")
    else:
        print("cooldown block on a new job: FAILED")
        return 1

    plan = generate_script(first.product, "morning", run_date, [], smoke, nonce="selftest")
    caption = make_caption(first.product, plan, smoke)
    checks = {
        "affiliate url in caption": first.product.affiliate_url in caption,
        "disclosure in caption": "affiliate" in caption.lower(),
        "hashtags in caption": "#" in caption,
        "script within word budget": plan.word_count <= smoke.script_max_words,
    }
    for name, ok in checks.items():
        print(f"{name}: {'ok' if ok else 'FAILED'}")
    return 0 if all(checks.values()) else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="Affiliate bot: scheduler, checks and dry-run helpers.",
    )
    parser.add_argument("--log-level", default=None, help="Override LOG_LEVEL")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="Run every preflight check")
    doctor.add_argument(
        "--connect",
        action="store_true",
        help="Also connect to Supabase and check the schema",
    )
    doctor.set_defaults(func=cmd_doctor)

    validate_db = sub.add_parser("validate-db", help="Check Supabase tables and RPCs")
    validate_db.set_defaults(func=cmd_validate_db)

    feed = sub.add_parser("feed", help="Show what the product feed returns")
    feed.add_argument("--limit", type=int, default=10)
    feed.set_defaults(func=cmd_feed)

    preview = sub.add_parser("preview", help="Rank products for one slot without publishing")
    preview.add_argument("--slot", choices=["morning", "afternoon", "evening"], default="morning")
    preview.add_argument("--limit", type=int, default=5)
    preview.set_defaults(func=cmd_preview)

    run_slot_cmd = sub.add_parser("run-slot", help="Run one slot now")
    run_slot_cmd.add_argument("--slot", choices=["morning", "afternoon", "evening"], required=True)
    run_slot_cmd.add_argument("--date", default=None, help="YYYY-MM-DD, defaults to today")
    run_slot_cmd.add_argument(
        "--images",
        nargs="*",
        default=[],
        help="Use local images instead of downloading product photos (dry run only)",
    )
    run_slot_cmd.add_argument("--music", default="", help="Local music file to mix")
    run_slot_cmd.set_defaults(func=cmd_run_slot)

    scheduler = sub.add_parser("run-scheduler", help="Start the long-running scheduler")
    scheduler.set_defaults(func=cmd_run_scheduler)

    report = sub.add_parser("report", help="Build and send the daily Telegram report")
    report.add_argument("--date", default=None, help="YYYY-MM-DD, defaults to today")
    report.set_defaults(func=cmd_report)

    smoke = sub.add_parser("smoke-render", help="Render a full 15s video from sample data")
    smoke.add_argument("--slot", choices=["morning", "afternoon", "evening"], default="morning")
    smoke.add_argument("--keep", action="store_true", help="Keep the temporary work directory")
    smoke.set_defaults(func=cmd_smoke_render)

    selftest = sub.add_parser("selftest", help="Offline selection, duplicate and caption checks")
    selftest.set_defaults(func=cmd_selftest)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = Settings()
    if args.log_level:
        settings.log_level = args.log_level.upper()
    setup_logging(settings.log_level)
    try:
        return int(args.func(args, settings))
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
