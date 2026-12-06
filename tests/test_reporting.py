from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from app.config import Settings
from app.models import Job, Promotion
from app.reporting import build_report, report_due
from app.repository import InMemoryRepository

RUN_DATE = date(2026, 12, 6)
TZ = ZoneInfo("Asia/Kolkata")


def seeded_repo(settings: Settings) -> InMemoryRepository:
    repo = InMemoryRepository(settings)
    job = repo.claim_job(RUN_DATE, "morning", "test")
    product_id = "p1"
    from tests.test_repository import make_candidate, make_product

    product = make_product(product_id)
    repo.upsert_products([product])
    repo.start_promotion(job.id, make_candidate(product), RUN_DATE, "morning")
    repo.update_promotion(
        job.id,
        {"script": "script text", "caption": "caption text", "status": "published"},
    )
    repo.begin_publication(job.id, "youtube")
    repo.finish_publication(
        job.id, "youtube", "published", post_id="yt1", permalink="https://youtube.com/shorts/yt1"
    )
    repo.begin_publication(job.id, "instagram")
    repo.finish_publication(job.id, "instagram", "failed", error="token expired")
    repo.finish_job(job.id, "succeeded", {"status": "partial"})
    return repo


def test_report_lists_slots_links_and_failures():
    settings = Settings(dry_run=False, database_mode="memory")
    repo = seeded_repo(settings)
    text = build_report(settings=settings, repo=repo, run_date=RUN_DATE)
    assert "Daily affiliate report" in text
    assert "06 Dec 2026" in text
    assert "Morning" in text
    assert "p1" in text
    assert "https://youtube.com/shorts/yt1" in text
    assert "instagram: failed" in text
    assert "token expired" in text
    assert "Afternoon" in text


def test_dry_run_report_is_labelled():
    settings = Settings(dry_run=True, database_mode="memory")
    repo = InMemoryRepository(settings)
    text = build_report(settings=settings, repo=repo, run_date=RUN_DATE)
    assert "(dry run)" in text
    assert "No slots ran today" in text


def test_report_due_window():
    settings = Settings(database_mode="memory")
    inside = datetime(2026, 12, 6, 21, 30, tzinfo=TZ)
    early = datetime(2026, 12, 6, 20, 59, tzinfo=TZ)
    late = datetime(2026, 12, 7, 0, 30, tzinfo=TZ)
    assert report_due(settings, RUN_DATE, inside) is True
    assert report_due(settings, RUN_DATE, early) is False
    assert report_due(settings, RUN_DATE, late) is False


def test_report_escapes_html_in_product_ids():
    settings = Settings(dry_run=False, database_mode="memory")
    repo = InMemoryRepository(settings)
    job = repo.claim_job(RUN_DATE, "morning", "test")
    repo.promotions[job.id] = Promotion(
        id="promo",
        job_id=job.id,
        external_id="<script>alert(1)</script>",
        run_date=RUN_DATE,
        slot="morning",
        status="published",
        score=70,
    )
    repo.finish_job(job.id, "succeeded", {})
    text = build_report(settings=settings, repo=repo, run_date=RUN_DATE)
    assert "<script>" not in text
    assert "&lt;script&gt;" in text


def test_today_uses_configured_timezone():
    from app.reporting import today

    settings = Settings(timezone="Asia/Kolkata", database_mode="memory")
    instant = datetime(2026, 12, 6, 20, 0, tzinfo=timezone.utc)  # 01:30 IST next day
    assert today(settings, instant) == date(2026, 12, 7)
