from __future__ import annotations

from datetime import date, datetime
import json
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from app.config import Settings
from app.pipeline import catchup_window_open
from app.repository import InMemoryRepository
from app.validation import run_doctor
from app.worker import Scheduler, _slot_due, next_run_summary, start_health_server

RUN_DATE = date(2026, 12, 6)
TZ = ZoneInfo("Asia/Kolkata")


def test_catchup_window_boundaries():
    settings = Settings(database_mode="memory")
    start = datetime(2026, 12, 6, 8, 0, tzinfo=TZ)
    assert catchup_window_open(settings, "morning", RUN_DATE, start) is True
    before = datetime(2026, 12, 6, 7, 59, tzinfo=TZ)
    assert catchup_window_open(settings, "morning", RUN_DATE, before) is False
    late = datetime(2026, 12, 6, 9, 31, tzinfo=TZ)
    assert catchup_window_open(settings, "morning", RUN_DATE, late) is False


def test_slot_due_picks_the_active_slot():
    settings = Settings(database_mode="memory")
    assert _slot_due(settings, RUN_DATE, datetime(2026, 12, 6, 8, 5, tzinfo=TZ)) == "morning"
    assert _slot_due(settings, RUN_DATE, datetime(2026, 12, 6, 13, 5, tzinfo=TZ)) == "afternoon"
    assert _slot_due(settings, RUN_DATE, datetime(2026, 12, 6, 19, 35, tzinfo=TZ)) == "evening"
    assert _slot_due(settings, RUN_DATE, datetime(2026, 12, 6, 11, 0, tzinfo=TZ)) is None


def test_tick_outside_windows_does_not_work():
    settings = Settings(database_mode="memory", dry_run=True)
    repo = InMemoryRepository(settings)
    scheduler = Scheduler(settings, repo)
    assert scheduler.tick(datetime(2026, 12, 6, 11, 0, tzinfo=TZ)) == []
    assert not repo.jobs


def test_report_slot_runs_once_without_telegram_credentials():
    settings = Settings(database_mode="memory", dry_run=True)
    repo = InMemoryRepository(settings)
    scheduler = Scheduler(settings, repo)
    when = datetime(2026, 12, 6, 21, 5, tzinfo=TZ)
    first = scheduler.tick(when)
    assert first == ["report:skipped"]
    second = scheduler.tick(when)
    assert second == []
    report_job = repo.jobs[(RUN_DATE, "report")]
    assert report_job.status == "succeeded"


def test_doctor_dry_run_has_no_blocking_problems():
    settings = Settings(dry_run=True, database_mode="memory", product_feed_url="sample://")
    report = run_doctor(settings, InMemoryRepository(settings))
    messages = [check.line() for check in report.failed]
    assert not report.failed, messages


def test_doctor_live_mode_blocks_without_credentials():
    settings = Settings(dry_run=False, database_mode="memory", product_feed_url="sample://")
    report = run_doctor(settings, InMemoryRepository(settings))
    names = {check.name for check in report.failed}
    assert "SUPABASE_URL" in names
    assert "YOUTUBE OAuth" in names
    assert "META_ACCESS_TOKEN" in names
    assert "TELEGRAM" in names


def test_doctor_flags_missing_feed():
    settings = Settings(dry_run=True, database_mode="memory", product_feed_url="", product_feed_file="")
    report = run_doctor(settings)
    warnings = {check.name for check in report.warnings}
    assert "product_feed" in warnings


def test_next_run_summary_is_ordered():
    settings = Settings(database_mode="memory")
    plan = next_run_summary(settings, datetime(2026, 12, 6, 12, 0, tzinfo=TZ))
    times = [when for _, when in plan]
    assert times == sorted(times)
    names = [name for name, _ in plan]
    assert "afternoon" in names and "evening" in names and "report" in names


def test_health_server_responds_ok():
    class _FakeTelegram:
        def send_message(self, text: str) -> dict:
            return {"status": "sent", "chunks": 1, "preview": text[:20]}

    server = start_health_server(0, host="127.0.0.1", telegram=_FakeTelegram())
    try:
        port = server.server_address[1]
        with urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8")) == {"status": "ok"}
        with urlopen(f"http://127.0.0.1:{port}/ping-telegram", timeout=2) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8"))["status"] == "sent"
    finally:
        server.shutdown()
        server.server_close()
