"""Publishing orchestration and metrics collection.

Each platform is tracked independently. A failure on Instagram never causes the
video to be uploaded to YouTube again, and vice versa. Before every attempt the
adapters reconcile by a job marker so a crash after a successful post does not
produce a duplicate.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date

from app.config import Settings
from app.models import Job, Product, Promotion, Publication, ScriptPlan, VideoAsset
from app.publishers import PublishError, PermanentPublishError, Publisher
from app.publishers.instagram import InstagramPublisher
from app.publishers.youtube import YouTubePublisher
from app.repository import Repository

log = logging.getLogger(__name__)


@dataclass(slots=True)
class PublishSummary:
    status: str
    results: dict[str, Publication] = field(default_factory=dict)

    @property
    def any_published(self) -> bool:
        return any(
            result.status in {"published", "dry_run"} for result in self.results.values()
        )

    @property
    def all_succeeded(self) -> bool:
        return bool(self.results) and all(
            result.status in {"published", "dry_run"} for result in self.results.values()
        )

    def to_detail(self) -> dict:
        return {
            "publish_status": self.status,
            "publications": {
                platform: {
                    "status": result.status,
                    "post_id": result.post_id,
                    "error": result.error[:500],
                }
                for platform, result in self.results.items()
            },
        }


def _redact(message: str, settings: Settings) -> str:
    text = message
    for secret in settings.secret_values():
        text = text.replace(secret, "***")
    return text[:2000]


def publish_all(
    *,
    job: Job,
    promotion: Promotion,
    product: Product,
    plan: ScriptPlan,
    caption: str,
    video_asset: VideoAsset,
    local_video_path: str,
    settings: Settings,
    repo: Repository,
    youtube: Publisher | None = None,
    instagram: Publisher | None = None,
    title: str = "",
) -> PublishSummary:
    marker = job.id[:13]
    targets: list[str] = []
    if settings.enable_youtube:
        targets.append("youtube")
    if settings.enable_instagram:
        targets.append("instagram")
    adapters: dict[str, Publisher] = {}
    if youtube is not None and settings.enable_youtube:
        adapters["youtube"] = youtube
    if instagram is not None and settings.enable_instagram:
        adapters["instagram"] = instagram

    if settings.dry_run:
        targets = list(adapters) or ["youtube", "instagram"]
    elif not adapters:
        raise RuntimeError("No publishers configured")

    results: dict[str, Publication] = {}
    for platform in targets:
        adapter = adapters.get(platform)
        if not settings.dry_run and adapter is None:
            raise RuntimeError(f"No publisher configured for {platform}")
        current = repo.get_publication(job.id, platform)
        if current and current.status in {"published", "dry_run"}:
            results[platform] = current
            continue

        if settings.dry_run:
            repo.begin_publication(job.id, platform)
            result = repo.finish_publication(
                job.id, platform, "dry_run", raw={"dry_run": True}
            )
            results[platform] = result
            repo.add_event(
                job.id,
                "info",
                "publish_dry_run",
                f"{platform} publishing skipped in dry-run mode",
            )
            continue

        repo.begin_publication(job.id, platform)
        try:
            existing = adapter.find_existing(marker)
            if existing:
                result = repo.finish_publication(
                    job.id,
                    platform,
                    "published",
                    post_id=existing.post_id,
                    permalink=existing.permalink,
                    raw=existing.raw,
                )
                results[platform] = result
                repo.add_event(
                    job.id,
                    "warning",
                    "publish_reconciled",
                    f"{platform} post already existed; recorded without re-upload",
                    {"post_id": existing.post_id},
                )
                continue

            outcome = adapter.publish(
                video_path=local_video_path,
                video_url=video_asset.public_url,
                title=title or product.title,
                caption=caption,
                marker=marker,
            )
            result = repo.finish_publication(
                job.id,
                platform,
                "published",
                post_id=outcome.post_id,
                permalink=outcome.permalink,
                raw=outcome.raw,
            )
            results[platform] = result
            repo.add_event(
                job.id,
                "info",
                "published",
                f"{platform} published",
                {"post_id": outcome.post_id, "permalink": outcome.permalink},
            )
        except (PublishError, PermanentPublishError) as exc:
            error = _redact(str(exc), settings)
            result = repo.finish_publication(
                job.id, platform, "failed", error=error
            )
            results[platform] = result
            repo.add_event(job.id, "error", "publish_failed", error, {"platform": platform})
            log.error("%s publishing failed for job %s: %s", platform, job.id, error)
        except Exception as exc:  # noqa: BLE001 - keep the other platform moving
            error = _redact(f"{type(exc).__name__}: {exc}", settings)
            result = repo.finish_publication(
                job.id, platform, "failed", error=error
            )
            results[platform] = result
            repo.add_event(job.id, "error", "publish_failed", error, {"platform": platform})
            log.exception("%s publishing crashed for job %s", platform, job.id)

    good = [result for result in results.values() if result.status in {"published", "dry_run"}]
    if settings.dry_run:
        status = "dry_run"
    elif good and len(good) == len(results):
        status = "published"
    elif good:
        status = "partial"
    else:
        status = "failed"

    return PublishSummary(status=status, results=results)


def default_publishers(
    settings: Settings,
) -> tuple[YouTubePublisher | None, InstagramPublisher | None]:
    return (
        YouTubePublisher(settings) if settings.enable_youtube else None,
        InstagramPublisher(settings) if settings.enable_instagram else None,
    )


def collect_metrics(
    *,
    settings: Settings,
    repo: Repository,
    run_date: date,
    youtube: YouTubePublisher | None = None,
    instagram: InstagramPublisher | None = None,
) -> dict:
    if settings.dry_run:
        return {"status": "skipped", "reason": "dry_run"}

    candidates = repo.metrics_candidates(days=7)
    if not candidates:
        return {"status": "ok", "collected": 0}

    youtube = youtube or YouTubePublisher(settings)
    instagram = instagram or InstagramPublisher(settings)
    errors: list[str] = []
    collected = 0

    youtube_posts = [
        row for row in candidates if row.get("platform") == "youtube" and row.get("post_id")
    ]
    if youtube_posts:
        try:
            stats = youtube.fetch_statistics([row["post_id"] for row in youtube_posts])
            for row in youtube_posts:
                raw = stats.get(row["post_id"])
                if raw is None:
                    continue
                repo.save_metrics(
                    row["id"],
                    run_date,
                    {
                        "views": raw.get("viewCount"),
                        "likes": raw.get("likeCount"),
                        "comments": raw.get("commentCount"),
                        "raw": raw,
                    },
                )
                collected += 1
        except Exception as exc:  # noqa: BLE001 - metrics must not block the report
            errors.append(f"YouTube metrics: {_redact(str(exc), settings)}")

    for row in candidates:
        if row.get("platform") != "instagram" or not row.get("post_id"):
            continue
        try:
            payload = instagram.fetch_insights(row["post_id"])
            repo.save_metrics(row["id"], run_date, payload)
            collected += 1
        except Exception as exc:  # noqa: BLE001
            errors.append(f"Instagram metrics: {_redact(str(exc), settings)}")

    return {
        "status": "ok" if not errors else "partial",
        "collected": collected,
        "errors": errors[:5],
    }
