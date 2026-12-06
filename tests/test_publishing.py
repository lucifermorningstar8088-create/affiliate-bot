from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import pytest

from app.config import Settings
from app.models import (
    Job,
    Product,
    Promotion,
    Publication,
    ScriptPlan,
    VideoAsset,
)
from app.publish import publish_all
from app.publishers import PermanentPublishError, PublishError, PublishOutcome
from app.repository import InMemoryRepository

RUN_DATE = date(2026, 12, 6)


@dataclass
class FakePublisher:
    platform: str
    outcome: PublishOutcome | None = None
    error: Exception | None = None
    existing: PublishOutcome | None = None
    publish_calls: int = 0
    find_calls: int = 0
    seen: list[dict] = field(default_factory=list)

    def find_existing(self, marker: str) -> PublishOutcome | None:
        self.find_calls += 1
        return self.existing

    def publish(self, *, video_path, video_url, title, caption, marker):
        self.publish_calls += 1
        self.seen.append(
            {
                "video_path": video_path,
                "video_url": video_url,
                "title": title,
                "caption": caption,
                "marker": marker,
            }
        )
        if self.error is not None:
            raise self.error
        assert self.outcome is not None
        return self.outcome


@pytest.fixture()
def world():
    settings = Settings(dry_run=False, database_mode="memory")
    repo = InMemoryRepository(settings)
    product = Product(
        external_id="p1",
        title="Steel Water Bottle 1 Litre",
        url="https://www.meesho.com/p1",
        affiliate_url="https://www.meesho.com/p1?aff=abc",
        image_urls=["https://cdn.example.com/1.jpg"],
        price=349,
        rating=4.2,
        review_count=400,
    )
    job = Job(
        id="1234567890abcdef",
        run_date=RUN_DATE,
        slot="morning",
        status="running",
        attempts=1,
    )
    promotion = Promotion(
        id="promo-1",
        job_id=job.id,
        external_id=product.external_id,
        run_date=RUN_DATE,
        slot="morning",
        status="selected",
        score=70,
    )
    plan = ScriptPlan("hook", "body", "cta", "benefit", "t", "template", "english")
    asset = VideoAsset(
        job_id=job.id,
        storage_path="videos/x.mp4",
        public_url="https://storage.example/x.mp4",
        duration=15.0,
        width=1080,
        height=1920,
        fps=30.0,
        size_bytes=1000,
        checksum="abc",
    )
    return settings, repo, job, promotion, product, plan, asset


def run(settings, repo, job, promotion, product, plan, asset, youtube, instagram):
    return publish_all(
        job=job,
        promotion=promotion,
        product=product,
        plan=plan,
        caption="caption with https://www.meesho.com/p1?aff=abc",
        video_asset=asset,
        local_video_path="C:/tmp/video.mp4",
        settings=settings,
        repo=repo,
        youtube=youtube,
        instagram=instagram,
        title="Steel Water Bottle #Shorts",
    )


def test_dry_run_marks_both_platforms_without_calling_them(world):
    settings, repo, job, promotion, product, plan, asset = world
    settings.dry_run = True
    youtube = FakePublisher("youtube")
    instagram = FakePublisher("instagram")
    summary = run(settings, repo, job, promotion, product, plan, asset, None, None)
    assert summary.status == "dry_run"
    assert youtube.publish_calls == 0 and instagram.publish_calls == 0


def test_both_platforms_publish(world):
    settings, repo, job, promotion, product, plan, asset = world
    youtube = FakePublisher(
        "youtube", outcome=PublishOutcome("youtube", "published", post_id="yt1", permalink="https://y/yt1")
    )
    instagram = FakePublisher(
        "instagram",
        outcome=PublishOutcome("instagram", "published", post_id="ig1", permalink="https://i/ig1"),
    )
    summary = run(settings, repo, job, promotion, product, plan, asset, youtube, instagram)
    assert summary.status == "published"
    assert repo.get_publication(job.id, "youtube").post_id == "yt1"
    assert repo.get_publication(job.id, "instagram").post_id == "ig1"
    assert youtube.seen[0]["marker"] == job.id[:13]


def test_failed_instagram_never_reuploads_youtube_on_retry(world):
    settings, repo, job, promotion, product, plan, asset = world
    youtube = FakePublisher(
        "youtube", outcome=PublishOutcome("youtube", "published", post_id="yt1")
    )
    failing = FakePublisher("instagram", error=PermanentPublishError("rate limited"))
    first = run(settings, repo, job, promotion, product, plan, asset, youtube, failing)
    assert first.status == "partial"
    assert repo.get_publication(job.id, "instagram").status == "failed"
    assert youtube.publish_calls == 1

    healthy = FakePublisher(
        "instagram", outcome=PublishOutcome("instagram", "published", post_id="ig1")
    )
    second = run(settings, repo, job, promotion, product, plan, asset, youtube, healthy)
    assert second.status == "published"
    assert youtube.publish_calls == 1
    assert healthy.publish_calls == 1


def test_reconciliation_records_existing_post_without_upload(world):
    settings, repo, job, promotion, product, plan, asset = world
    existing = PublishOutcome(
        "youtube", "published", post_id="yt-existing", permalink="https://y/old"
    )
    youtube = FakePublisher("youtube", existing=existing)
    instagram = FakePublisher(
        "instagram", outcome=PublishOutcome("instagram", "published", post_id="ig1")
    )
    summary = run(settings, repo, job, promotion, product, plan, asset, youtube, instagram)
    assert summary.status == "published"
    assert youtube.publish_calls == 0
    assert repo.get_publication(job.id, "youtube").post_id == "yt-existing"


def test_permanent_failure_does_not_stop_other_platform(world):
    settings, repo, job, promotion, product, plan, asset = world
    youtube = FakePublisher("youtube", error=PermanentPublishError("quota exceeded"))
    instagram = FakePublisher(
        "instagram", outcome=PublishOutcome("instagram", "published", post_id="ig1")
    )
    summary = run(settings, repo, job, promotion, product, plan, asset, youtube, instagram)
    assert summary.status == "partial"
    assert repo.get_publication(job.id, "youtube").status == "failed"
    assert repo.get_publication(job.id, "instagram").status == "published"
    events = [event["event"] for event in repo.events]
    assert "publish_failed" in events and "published" in events


def test_all_platforms_failing_reports_failed(world):
    settings, repo, job, promotion, product, plan, asset = world
    youtube = FakePublisher("youtube", error=PublishError("network", retryable=True))
    instagram = FakePublisher("instagram", error=PublishError("network", retryable=True))
    summary = run(settings, repo, job, promotion, product, plan, asset, youtube, instagram)
    assert summary.status == "failed"
    assert all(p.status == "failed" for p in summary.results.values())


def test_no_publishers_in_live_mode_raises(world):
    settings, repo, job, promotion, product, plan, asset = world
    with pytest.raises(RuntimeError):
        run(settings, repo, job, promotion, product, plan, asset, None, None)


def test_youtube_only_mode_skips_instagram(world):
    settings, repo, job, promotion, product, plan, asset = world
    settings.enable_instagram = False
    youtube = FakePublisher(
        "youtube", outcome=PublishOutcome("youtube", "published", post_id="yt1")
    )
    summary = run(settings, repo, job, promotion, product, plan, asset, youtube, None)
    assert summary.status == "published"
    assert list(summary.results) == ["youtube"]
    assert repo.get_publication(job.id, "instagram") is None
