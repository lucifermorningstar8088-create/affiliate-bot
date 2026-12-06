from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.config import Settings
from app.models import Candidate, Product, Publication, VideoAsset
from app.repository import InMemoryRepository, ProductBlocked

RUN_DATE = date(2026, 12, 6)


def make_product(external_id: str = "p1", category: str = "home-kitchen") -> Product:
    return Product(
        external_id=external_id,
        title="Steel Water Bottle 1 Litre",
        url="https://www.meesho.com/p1",
        affiliate_url="https://www.meesho.com/p1?aff=abc",
        image_urls=["https://cdn.example.com/1.jpg"],
        price=349,
        rating=4.2,
        review_count=400,
        category=category,
    )


def make_candidate(product: Product) -> Candidate:
    return Candidate(
        product=product,
        score=72.5,
        components={"slot": 18.0},
        reasons=["ok"],
        warnings=[],
        use_cases={"hydration": 1.0},
    )


def repo(**overrides) -> InMemoryRepository:
    return InMemoryRepository(Settings(**overrides))


def test_first_claim_locks_and_second_claim_is_refused():
    r = repo()
    first = r.claim_job(RUN_DATE, "morning", "worker-a")
    assert first is not None and first.attempts == 1
    assert r.claim_job(RUN_DATE, "morning", "worker-b") is None


def test_heartbeat_requires_owner():
    r = repo()
    job = r.claim_job(RUN_DATE, "morning", "worker-a")
    assert r.heartbeat_job(job.id, "worker-a") is True
    assert r.heartbeat_job(job.id, "worker-b") is False


def test_finished_job_is_never_claimed_again():
    r = repo()
    job = r.claim_job(RUN_DATE, "morning", "worker-a")
    r.finish_job(job.id, "succeeded", {})
    assert r.claim_job(RUN_DATE, "morning", "worker-a") is None


def test_failed_job_waits_for_retry_after():
    r = repo()
    job = r.claim_job(RUN_DATE, "morning", "worker-a")
    r.fail_job(job.id, "boom", 300)
    assert r.claim_job(RUN_DATE, "morning", "worker-a") is None
    future = r.now() + timedelta(seconds=301)
    r.now = lambda: future
    again = r.claim_job(RUN_DATE, "morning", "worker-a")
    assert again is not None and again.attempts == 2


def test_attempt_limit_is_enforced():
    r = repo(max_job_attempts=2)
    for expected in (1, 2):
        job = r.claim_job(RUN_DATE, "morning", "worker-a")
        assert job is not None and job.attempts == expected
        r.fail_job(job.id, "boom", 0)
    assert r.claim_job(RUN_DATE, "morning", "worker-a") is None


def test_promotion_reservation_is_idempotent_per_job():
    r = repo()
    product = make_product()
    r.upsert_products([product])
    job = r.claim_job(RUN_DATE, "morning", "w")
    first = r.start_promotion(job.id, make_candidate(product), RUN_DATE, "morning")
    second = r.start_promotion(job.id, make_candidate(product), RUN_DATE, "morning")
    assert first.id == second.id
    assert len(r.promotions) == 1


def test_cooldown_blocks_same_product_on_new_job():
    r = repo()
    product = make_product()
    morning = r.claim_job(RUN_DATE, "morning", "w")
    r.start_promotion(morning.id, make_candidate(product), RUN_DATE, "morning")
    r.finish_job(morning.id, "succeeded", {})
    afternoon = r.claim_job(RUN_DATE, "afternoon", "w")
    with pytest.raises(ProductBlocked):
        r.start_promotion(afternoon.id, make_candidate(product), RUN_DATE, "afternoon")


def test_cooldown_expires_after_window():
    r = repo(product_cooldown_days=30)
    product = make_product()
    job = r.claim_job(RUN_DATE, "morning", "w")
    r.start_promotion(job.id, make_candidate(product), RUN_DATE, "morning")
    r.finish_job(job.id, "succeeded", {})
    later = r.now() + timedelta(days=31)
    r.now = lambda: later
    new_date = later.date()
    job2 = r.claim_job(new_date, "morning", "w")
    promotion = r.start_promotion(job2.id, make_candidate(product), new_date, "morning")
    assert promotion.external_id == product.external_id


def test_dry_run_does_not_consume_the_cooldown():
    r = repo()
    product = make_product()
    job = r.claim_job(RUN_DATE, "morning", "w")
    promotion = r.start_promotion(job.id, make_candidate(product), RUN_DATE, "morning")
    r.update_promotion(job.id, {"status": "dry_run"})
    r.finish_job(job.id, "succeeded", {"status": "dry_run"})
    assert product.external_id not in r.recent_promoted_ids(30)
    assert r.category_usage(3) == {}
    next_day = RUN_DATE + timedelta(days=1)
    job2 = r.claim_job(next_day, "morning", "w")
    second = r.start_promotion(job2.id, make_candidate(product), next_day, "morning")
    assert second.id != promotion.id


def test_failed_promotion_does_not_block_retry():
    r = repo()
    product = make_product()
    job = r.claim_job(RUN_DATE, "morning", "w")
    promotion = r.start_promotion(job.id, make_candidate(product), RUN_DATE, "morning")
    r.update_promotion(job.id, {"status": "failed"})
    r.finish_job(job.id, "failed", {})
    job2 = r.claim_job(RUN_DATE, "afternoon", "w")
    second = r.start_promotion(job2.id, make_candidate(product), RUN_DATE, "afternoon")
    assert second.id != promotion.id


def test_publication_success_is_sticky():
    r = repo()
    r.begin_publication("job-1", "youtube")
    r.finish_publication("job-1", "youtube", "published", post_id="abc", permalink="https://y/abc")
    r.begin_publication("job-1", "youtube")
    r.finish_publication("job-1", "youtube", "failed", error="later failure")
    publication = r.get_publication("job-1", "youtube")
    assert publication.status == "published"
    assert publication.post_id == "abc"
    assert publication.attempt_count == 2


def test_video_round_trip_and_daily_data():
    r = repo()
    job = r.claim_job(RUN_DATE, "morning", "w")
    product = make_product()
    r.upsert_products([product])
    r.start_promotion(job.id, make_candidate(product), RUN_DATE, "morning")
    asset = VideoAsset(
        job_id=job.id,
        storage_path="videos/x.mp4",
        public_url="https://storage/x.mp4",
        duration=15.0,
        width=1080,
        height=1920,
        fps=30.0,
        size_bytes=1000,
        checksum="abc",
    )
    r.save_video(asset)
    assert r.get_video(job.id) == asset
    v = r.daily_data(RUN_DATE)["videos"][0]
    assert v["public_url"] == "https://storage/x.mp4"


def test_script_history_is_bounded():
    r = repo()
    for index in range(3):
        job = r.claim_job(RUN_DATE + timedelta(days=index), "morning", "w")
        product = make_product(external_id=f"p{index}")
        r.upsert_products([product])
        r.start_promotion(job.id, make_candidate(product), job.run_date, "morning")
        r.update_promotion(job.id, {"script": f"script {index}"})
    assert len(r.recent_scripts()) == 3
    assert len(r.recent_scripts(limit=2)) == 2
