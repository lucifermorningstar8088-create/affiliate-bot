"""Slot pipeline.

One call to :func:`run_slot` handles a single scheduled slot end to end:
load the authorized feed, rank products, reserve a product, write the script,
synthesize the voiceover, render the 15 second video, store it, publish it and
record the outcome. Every step is guarded so a restart resumes rather than
duplicates: the job row is the lock, the promotion row carries the state, and
platform adapters reconcile by upload marker before retrying.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.config import Settings
from app.content import generate_script, make_caption, make_youtube_title
from app.feed import FeedError, load_feed
from app.models import Job, Product, Promotion, ScriptPlan, VideoAsset, VideoResult
from app.publish import collect_metrics, default_publishers, publish_all
from app.repository import ProductBlocked, Repository
from app.research import rank_products
from app.storage import upload_video
from app.telegram import TelegramClient
from app.tts import TTSUnavailable, Voiceover, synthesize_voiceover
from app.video import render_video

log = logging.getLogger(__name__)

SLOT_LABELS = {
    "morning": "morning",
    "afternoon": "afternoon",
    "evening": "evening",
}


class SkipSlot(RuntimeError):
    """A slot was deliberately not published, with a human readable reason."""


@dataclass(slots=True)
class SlotOutcome:
    status: str
    slot: str
    run_date: date
    job_id: str = ""
    external_id: str = ""
    product_title: str = ""
    video_path: str = ""
    video_url: str = ""
    publications: dict[str, dict[str, str]] = field(default_factory=dict)
    reason: str = ""
    attempts: int = 0

    def to_detail(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "slot": self.slot,
            "run_date": self.run_date.isoformat(),
            "job_id": self.job_id,
            "external_id": self.external_id,
            "product_title": self.product_title[:200],
            "video_path": self.video_path,
            "video_url": self.video_url,
            "publications": self.publications,
            "reason": self.reason,
        }


class JobHeartbeat:
    """Keeps the job lock alive while a long render or upload runs."""

    def __init__(self, repo: Repository, job_id: str, worker_id: str, interval: int):
        self._repo = repo
        self._job_id = job_id
        self._worker_id = worker_id
        self._interval = max(interval, 30)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                if not self._repo.heartbeat_job(self._job_id, self._worker_id):
                    log.warning("Lost the lock on job %s", self._job_id)
                    return
            except Exception as exc:  # noqa: BLE001 - heartbeat is best effort
                log.warning("Job heartbeat failed for %s: %s", self._job_id, exc)

    def __enter__(self) -> "JobHeartbeat":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


def _retry_delay(settings: Settings, attempts: int) -> int:
    base = settings.job_retry_base_seconds
    delay = min(base * (2 ** max(attempts - 1, 0)), settings.job_retry_max_seconds)
    return int(delay)


def _select_promotion(
    *,
    repo: Repository,
    job: Job,
    products: list[Product],
    settings: Settings,
    run_date: date,
    slot: str,
) -> tuple[Promotion, Product, dict[str, Any]]:
    cooldown_ids = repo.recent_promoted_ids(settings.product_cooldown_days)
    category_usage = repo.category_usage(settings.category_diversity_days)
    live = not settings.dry_run

    usable = [p for p in products if p.external_id not in cooldown_ids]
    if not usable:
        raise SkipSlot(
            f"every product in the feed is inside the {settings.product_cooldown_days} day cooldown"
        )

    ranking = rank_products(
        usable,
        slot,
        run_date=run_date,
        category_usage=category_usage,
        settings=settings,
        live=live,
    )
    repo.record_research(ranking.candidates, run_date, slot)
    if not ranking.candidates:
        raise SkipSlot(
            f"no product passed the quality gates out of {ranking.evaluated} "
            f"({ranking.rejection_summary()})"
        )

    blockers: list[str] = []
    for candidate in ranking.candidates[: settings.max_candidates_to_try]:
        try:
            promotion = repo.start_promotion(job.id, candidate, run_date, slot)
        except ProductBlocked as exc:
            blockers.append(f"{candidate.product.external_id}: {exc}")
            continue
        repo.add_event(
            job.id,
            "info",
            "product_selected",
            f"{candidate.product.external_id} score {candidate.score:.1f}",
            {
                "score": candidate.score,
                "components": candidate.components,
                "reasons": candidate.reasons[:12],
                "warnings": candidate.warnings,
            },
        )
        return promotion, candidate.product, {
            "score": candidate.score,
            "components": candidate.components,
            "reasons": candidate.reasons,
            "warnings": candidate.warnings,
            "use_cases": candidate.use_cases,
            "evaluated": ranking.evaluated,
            "rejections": dict(ranking.rejections),
        }

    raise SkipSlot("all top candidates were blocked by the cooldown guard: " + "; ".join(blockers[:3]))


def _produce_voiceover(
    plan: ScriptPlan,
    *,
    settings: Settings,
    job_id: str,
    work_dir: Path,
) -> Voiceover | None:
    if settings.tts_provider == "disabled":
        if not settings.dry_run and not settings.allow_silent_video:
            raise SkipSlot(
                "voiceover is required for live publishing. Set TTS_PROVIDER=elevenlabs "
                "with ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID, or explicitly set "
                "ALLOW_SILENT_VIDEO=true."
            )
        log.warning("Voiceover disabled; rendering a silent video (dry_run=%s)", settings.dry_run)
        return None

    try:
        return synthesize_voiceover(
            plan.spoken_text,
            str(work_dir / "voiceover.mp3"),
            settings,
            job_id=job_id,
        )
    except TTSUnavailable as exc:
        if settings.dry_run or settings.allow_silent_video:
            log.warning("Voiceover unavailable, continuing silently: %s", exc)
            return None
        raise SkipSlot(f"voiceover failed and silent mode is not allowed: {exc}") from exc


def _store_video(
    result: VideoResult,
    *,
    job_id: str,
    run_date: date,
    settings: Settings,
    repo: Repository,
) -> VideoAsset:
    storage_path = result.path
    public_url = ""
    if not settings.dry_run:
        storage_path, public_url = upload_video(result.path, job_id, run_date, settings)

    asset = VideoAsset(
        job_id=job_id,
        storage_path=storage_path,
        public_url=public_url,
        duration=result.duration,
        width=result.width,
        height=result.height,
        fps=result.fps,
        size_bytes=result.size_bytes,
        checksum=result.checksum,
    )
    repo.save_video(asset)
    return asset


def run_slot(
    settings: Settings,
    repo: Repository,
    slot: str,
    *,
    run_date: date | None = None,
    worker_id: str = "worker",
    local_images: list[str] | None = None,
    local_music: str | None = None,
    telegram: TelegramClient | None = None,
) -> SlotOutcome:
    if slot not in SLOT_LABELS:
        raise ValueError(f"Unknown slot: {slot}")

    run_date = run_date or datetime.now(timezone.utc).astimezone(ZoneInfo(settings.timezone)).date()
    job = repo.claim_job(run_date, slot, worker_id)
    if job is None:
        log.info("Slot %s on %s is already finished, locked or out of attempts", slot, run_date)
        return SlotOutcome(
            status="no_job",
            slot=slot,
            run_date=run_date,
            reason="job already completed, locked by another worker, or out of attempts",
        )

    log.info("Running job %s for %s %s (attempt %s)", job.id, run_date, slot, job.attempts)
    outcome = SlotOutcome(status="running", slot=slot, run_date=run_date, job_id=job.id, attempts=job.attempts)
    heartbeat = JobHeartbeat(repo, job.id, worker_id, settings.job_lock_seconds // 3)

    try:
        with heartbeat:
            outcome = _run_pipeline(
                settings,
                repo,
                job,
                slot,
                run_date,
                outcome,
                local_images=local_images,
                local_music=local_music,
            )
        if outcome.status == "skipped":
            repo.finish_job(job.id, "skipped", outcome.to_detail())
        elif outcome.status in {"published", "dry_run", "partial"}:
            if outcome.status == "partial":
                repo.fail_job(
                    job.id,
                    outcome.reason or "one platform failed",
                    _retry_delay(settings, job.attempts),
                )
            else:
                repo.finish_job(job.id, "succeeded", outcome.to_detail())
        else:
            repo.finish_job(job.id, "failed", outcome.to_detail())
        return outcome
    except SkipSlot as exc:
        log.warning("Skipping %s %s: %s", run_date, slot, exc)
        repo.add_event(job.id, "warning", "slot_skipped", str(exc))
        outcome.status = "skipped"
        outcome.reason = str(exc)
        repo.finish_job(job.id, "skipped", outcome.to_detail())
        return outcome
    except Exception as exc:  # noqa: BLE001 - the job must be recorded either way
        message = f"{type(exc).__name__}: {exc}"
        log.exception("Job %s failed", job.id)
        repo.add_event(job.id, "error", "job_failed", message[:1900])
        retry_seconds = _retry_delay(settings, job.attempts)
        is_final = job.attempts >= settings.max_job_attempts
        outcome.status = "failed"
        outcome.reason = message[:1900]
        if is_final:
            repo.finish_job(job.id, "failed", outcome.to_detail())
            if settings.alert_on_final_failure and telegram is not None:
                telegram.send_alert(
                    f"{slot} slot failed permanently",
                    f"{run_date.isoformat()}\n<code>{message[:900]}</code>",
                )
        else:
            repo.fail_job(job.id, message, retry_seconds)
        return outcome


def _run_pipeline(
    settings: Settings,
    repo: Repository,
    job: Job,
    slot: str,
    run_date: date,
    outcome: SlotOutcome,
    *,
    local_images: list[str] | None,
    local_music: str | None,
) -> SlotOutcome:
    if not (settings.product_feed_url or settings.product_feed_file):
        raise SkipSlot(
            "no product feed configured. Set PRODUCT_FEED_URL or PRODUCT_FEED_FILE "
            "to an authorized feed with genuine affiliate links."
        )
    try:
        feed = load_feed(settings)
    except FeedError as exc:
        raise SkipSlot(f"product feed could not be read: {exc}") from exc
    if not feed.products:
        repo.record_feed_import(feed.source, feed.raw_item_count, 0, feed.rejected)
        raise SkipSlot(
            "the product feed returned no usable products"
            + (f" ({len(feed.rejected)} rejected rows)" if feed.rejected else "")
        )

    inserted = repo.upsert_products(feed.products)
    repo.record_feed_import(feed.source, feed.raw_item_count, inserted, feed.rejected)
    repo.add_event(
        job.id,
        "info",
        "feed_loaded",
        f"{inserted} products from {feed.source}",
        {"rejected": len(feed.rejected)},
    )

    catalog = repo.load_catalog(limit=5000)
    if not catalog:
        catalog = feed.products

    promotion, product, selection = _select_promotion(
        repo=repo,
        job=job,
        products=catalog,
        settings=settings,
        run_date=run_date,
        slot=slot,
    )
    outcome.external_id = product.external_id
    outcome.product_title = product.title
    repo.update_promotion(
        job.id,
        {"score": selection["score"], "category": product.category, "detail": selection},
    )

    plan = generate_script(
        product,
        slot,
        run_date,
        repo.recent_scripts(limit=30),
        settings,
        nonce=job.id[:8],
    )
    caption = make_caption(product, plan, settings, marker=job.id[:13])
    yt_title = make_youtube_title(product, settings)
    repo.update_promotion(
        job.id,
        {
            "script": plan.text,
            "script_variant": plan.variant,
            "caption": caption,
        },
    )
    repo.add_event(
        job.id,
        "info",
        "script_ready",
        f"{plan.provider} script, {plan.word_count} words",
        {"language": plan.language, "variant": plan.variant},
    )

    work_dir = Path(settings.video_output_dir) / "work" / job.id
    work_dir.mkdir(parents=True, exist_ok=True)
    voiceover = _produce_voiceover(plan, settings=settings, job_id=job.id, work_dir=work_dir)

    music = local_music or (settings.music_path or None)
    video_result = render_video(
        product,
        plan,
        slot,
        job.id,
        settings,
        voiceover=voiceover,
        music_path=music,
        local_images=local_images,
    )
    outcome.video_path = video_result.path
    repo.add_event(
        job.id,
        "info",
        "video_rendered",
        f"{video_result.duration:.2f}s {video_result.width}x{video_result.height}",
        {
            "size_bytes": video_result.size_bytes,
            "has_audio": video_result.has_audio,
            "checksum": video_result.checksum,
        },
    )

    asset = _store_video(
        video_result,
        job_id=job.id,
        run_date=run_date,
        settings=settings,
        repo=repo,
    )
    outcome.video_url = asset.public_url
    repo.update_promotion(job.id, {"status": "rendered"})

    if settings.dry_run:
        summary = publish_all(
            job=job,
            promotion=promotion,
            product=product,
            plan=plan,
            caption=caption,
            video_asset=asset,
            local_video_path=video_result.path,
            settings=settings,
            repo=repo,
            youtube=None,
            instagram=None,
            title=yt_title,
        )
    else:
        youtube, instagram = default_publishers(settings)
        summary = publish_all(
            job=job,
            promotion=promotion,
            product=product,
            plan=plan,
            caption=caption,
            video_asset=asset,
            local_video_path=video_result.path,
            settings=settings,
            repo=repo,
            youtube=youtube,
            instagram=instagram,
            title=yt_title,
        )

    outcome.publications = {
        platform: {
            "status": result.status,
            "post_id": result.post_id,
            "permalink": result.permalink,
            "error": result.error[:300],
        }
        for platform, result in summary.results.items()
    }

    promotion_status = {
        "published": "published",
        "partial": "partial",
        "dry_run": "dry_run",
        "failed": "failed",
    }.get(summary.status, "rendered")
    repo.update_promotion(job.id, {"status": promotion_status})

    if summary.status in {"published", "dry_run"}:
        outcome.status = summary.status
        log.info(
            "Job %s finished: %s %s (%s)",
            job.id,
            run_date,
            slot,
            product.external_id,
        )
    elif summary.status == "partial":
        failed = [
            platform
            for platform, result in summary.results.items()
            if result.status not in {"published", "dry_run"}
        ]
        outcome.status = "partial"
        outcome.reason = "failed platform(s): " + ", ".join(failed)
    else:
        outcome.status = "failed"
        errors = [
            f"{platform}: {result.error[:200]}"
            for platform, result in summary.results.items()
            if result.status not in {"published", "dry_run"}
        ]
        outcome.reason = "; ".join(errors) or "all platforms failed"
    return outcome


def collect_daily_metrics(settings: Settings, repo: Repository, run_date: date) -> dict[str, Any]:
    if settings.dry_run:
        return {"status": "skipped", "reason": "dry_run"}
    try:
        return collect_metrics(settings=settings, repo=repo, run_date=run_date)
    except Exception as exc:  # noqa: BLE001 - metrics never block the report
        log.warning("Metrics collection failed: %s", exc)
        return {"status": "failed", "error": str(exc)[:300]}


def next_slot_deadline(settings: Settings, slot: str, run_date: date) -> datetime:
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(settings.timezone)
    slot_time = settings.slot_times[slot]
    return datetime.combine(run_date, slot_time, tzinfo=tz)


def catchup_window_open(settings: Settings, slot: str, run_date: date, now: datetime) -> bool:
    deadline = next_slot_deadline(settings, slot, run_date)
    return deadline <= now <= deadline + timedelta(minutes=settings.slot_catchup_minutes)
