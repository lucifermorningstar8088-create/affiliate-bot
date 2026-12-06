from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

import pytest

from app.config import Settings
from app.media import resolve_font
from app.models import Product, ScriptPlan
from app.pipeline import SkipSlot, _produce_voiceover, run_slot
from app.repository import InMemoryRepository

RUN_DATE = date(2026, 12, 6)


def has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def smoke_settings(tmp_path: Path) -> Settings:
    return Settings(
        dry_run=True,
        database_mode="memory",
        tts_provider="disabled",
        product_feed_url="sample://",
        video_output_dir=str(tmp_path / "video"),
        min_product_score=40,
    )


@pytest.mark.skipif(not has_ffmpeg(), reason="ffmpeg is not installed")
def test_dry_run_pipeline_renders_and_records(tmp_path):
    from app.video import render_placeholder_image

    settings = smoke_settings(tmp_path)
    repo = InMemoryRepository(settings)
    images: list[str] = []
    for index in range(3):
        path = tmp_path / f"scene_{index}.jpg"
        render_placeholder_image(path, f"Scene {index + 1}", settings)
        images.append(str(path))

    outcome = run_slot(
        settings,
        repo,
        "morning",
        run_date=RUN_DATE,
        worker_id="test",
        local_images=images,
    )
    assert outcome.status == "dry_run", outcome.reason
    assert outcome.video_path and Path(outcome.video_path).is_file()
    assert outcome.publications["youtube"]["status"] == "dry_run"
    assert outcome.publications["instagram"]["status"] == "dry_run"

    job = next(iter(repo.jobs.values()))
    assert job.status == "succeeded"
    promotion = repo.get_promotion(job.id)
    assert promotion is not None and promotion.status == "dry_run"
    assert promotion.script and promotion.caption
    assert settings.product_feed_url == "sample://"

    asset = repo.get_video(job.id)
    assert asset is not None
    assert abs(asset.duration - 15.0) <= 0.2
    assert (asset.width, asset.height) == (1080, 1920)
    assert asset.fps == pytest.approx(30.0, abs=0.5)


@pytest.mark.skipif(not has_ffmpeg(), reason="ffmpeg is not installed")
def test_second_run_of_finished_slot_does_nothing(tmp_path):
    from app.video import render_placeholder_image

    settings = smoke_settings(tmp_path)
    repo = InMemoryRepository(settings)
    images: list[str] = []
    for index in range(2):
        path = tmp_path / f"scene_{index}.jpg"
        render_placeholder_image(path, f"Scene {index + 1}", settings)
        images.append(str(path))

    first = run_slot(
        settings, repo, "morning", run_date=RUN_DATE, worker_id="test", local_images=images
    )
    assert first.status == "dry_run"
    before = len(repo.events)
    second = run_slot(
        settings, repo, "morning", run_date=RUN_DATE, worker_id="test", local_images=images
    )
    assert second.status == "no_job"
    assert len(repo.events) == before


def test_missing_feed_skips_instead_of_failing(tmp_path):
    settings = Settings(
        dry_run=True,
        database_mode="memory",
        product_feed_url="",
        product_feed_file="",
        video_output_dir=str(tmp_path),
    )
    repo = InMemoryRepository(settings)
    outcome = run_slot(settings, repo, "morning", run_date=RUN_DATE, worker_id="test")
    assert outcome.status == "skipped"
    assert "no product feed configured" in outcome.reason
    job = next(iter(repo.jobs.values()))
    assert job.status == "skipped"


def test_live_run_refuses_sample_catalog(tmp_path):
    settings = Settings(
        dry_run=False,
        database_mode="memory",
        product_feed_url="sample://",
        video_output_dir=str(tmp_path),
    )
    repo = InMemoryRepository(settings)
    outcome = run_slot(settings, repo, "morning", run_date=RUN_DATE, worker_id="test")
    assert outcome.status == "skipped"
    assert "sample" in outcome.reason.lower() or "quality gates" in outcome.reason.lower()


def test_voiceover_is_required_live_unless_silent_allowed(tmp_path):
    plan = ScriptPlan("hook", "body", "cta", "benefit", "t", "template", "english")
    settings = Settings(dry_run=False, tts_provider="disabled", allow_silent_video=False)
    with pytest.raises(SkipSlot, match="voiceover is required"):
        _produce_voiceover(plan, settings=settings, job_id="job", work_dir=tmp_path)


def test_silent_override_is_explicit(tmp_path):
    plan = ScriptPlan("hook", "body", "cta", "benefit", "t", "template", "english")
    settings = Settings(dry_run=False, tts_provider="disabled", allow_silent_video=True)
    assert _produce_voiceover(plan, settings=settings, job_id="job", work_dir=tmp_path) is None


def test_font_resolves_on_this_machine():
    settings = Settings()
    assert Path(resolve_font(settings)).is_file()
