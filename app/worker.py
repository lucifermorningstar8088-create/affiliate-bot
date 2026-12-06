"""Scheduler loop.

A single synchronous process wakes every WORKER_POLL_SECONDS and runs whatever
is due: one content slot, or the daily report. Job rows in Postgres provide the
locks, so running two instances is safe: only one claims a slot.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import threading
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

from app.config import Settings
from app.pipeline import catchup_window_open, collect_daily_metrics, run_slot
from app.reporting import report_due, send_daily_report
from app.repository import Repository, make_repository
from app.telegram import TelegramClient, escape

log = logging.getLogger(__name__)

SLOTS = ("morning", "afternoon", "evening")


def _now(settings: Settings) -> datetime:
    return datetime.now(timezone.utc).astimezone(ZoneInfo(settings.timezone))


def _slot_due(settings: Settings, run_date: date, now: datetime) -> str | None:
    for slot in SLOTS:
        if catchup_window_open(settings, slot, run_date, now):
            return slot
    return None


class Scheduler:
    def __init__(self, settings: Settings, repo: Repository | None = None, worker_id: str = ""):
        self.settings = settings
        self.repo = repo or make_repository(settings)
        self.worker_id = worker_id or f"worker-{id(self):x}"
        self.telegram = TelegramClient(settings)
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def tick(self, now: datetime | None = None) -> list[str]:
        moment = now or _now(self.settings)
        run_date = moment.date()
        worked: list[str] = []

        slot = _slot_due(self.settings, run_date, moment)
        if slot and not self._stop.is_set():
            outcome = run_slot(
                self.settings,
                self.repo,
                slot,
                run_date=run_date,
                worker_id=f"{self.worker_id}:{slot}",
                telegram=self.telegram,
            )
            worked.append(f"{slot}:{outcome.status}")
            log.info("Slot %s on %s -> %s %s", slot, run_date, outcome.status, outcome.reason[:200])

        if report_due(self.settings, run_date, moment) and not self._stop.is_set():
            report_status = self._run_report(run_date)
            if report_status:
                worked.append(f"report:{report_status}")

        return worked

    def _run_report(self, run_date: date) -> str:
        job = self.repo.claim_job(run_date, "report", f"{self.worker_id}:report")
        if job is None:
            return ""
        metrics = collect_daily_metrics(self.settings, self.repo, run_date)
        try:
            result = send_daily_report(
                settings=self.settings,
                repo=self.repo,
                run_date=run_date,
                telegram=self.telegram,
                metrics=metrics,
            )
        except Exception as exc:  # noqa: BLE001 - report failure must be recorded
            message = f"{type(exc).__name__}: {exc}"
            log.exception("Daily report failed")
            self.repo.add_event(job.id, "error", "report_failed", message[:1900])
            self.repo.fail_job(job.id, message, self.settings.job_retry_base_seconds)
            return "failed"

        status = result.get("status")
        detail = {"report": result, "metrics": metrics}
        if status in {"sent", "skipped"}:
            self.repo.finish_job(job.id, "succeeded", detail)
            return str(status)
        self.repo.add_event(
            job.id,
            "error",
            "report_failed",
            str(result.get("error") or "Telegram did not send the report")[:1900],
        )
        self.repo.fail_job(
            job.id,
            str(result.get("error") or "Telegram send failed"),
            self.settings.job_retry_base_seconds,
        )
        return "failed"

    def run_forever(self) -> None:
        self._install_signal_handlers()
        health_server = start_health_server_from_env(self.telegram)
        log.info(
            "Scheduler started (tz=%s, dry_run=%s, slots=%s, report=%s)",
            self.settings.timezone,
            self.settings.dry_run,
            ", ".join(f"{name} {value}" for name, value in self.settings.slot_times.items()),
            self.settings.report_time,
        )
        if self.settings.dry_run:
            log.warning("DRY_RUN is on. Nothing will be posted to YouTube or Instagram.")
        failures = 0
        try:
            while not self._stop.is_set():
                try:
                    self.tick()
                    failures = 0
                except Exception as exc:  # noqa: BLE001 - the loop must survive tick errors
                    failures += 1
                    log.exception("Scheduler tick failed (%s in a row)", failures)
                    if failures == 3 and self.settings.alert_on_final_failure:
                        self.telegram.send_alert(
                            "Scheduler tick failing",
                            f"<code>{escape(str(exc)[:800])}</code>",
                        )
                self._stop.wait(self.settings.worker_poll_seconds)
        finally:
            if health_server is not None:
                health_server.shutdown()
                health_server.server_close()
        log.info("Scheduler stopped")

    def _install_signal_handlers(self) -> None:
        def _handle(signum: int, _frame: object) -> None:
            log.info("Received signal %s, shutting down after the current step", signum)
            self.stop()

        for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                signal.signal(sig, _handle)
            except (ValueError, OSError):
                log.debug("Could not install handler for %s", name)


def start_health_server(
    port: int,
    host: str = "0.0.0.0",
    telegram: TelegramClient | None = None,
) -> ThreadingHTTPServer:
    """Start a lightweight HTTP health server for free web-service hosts like Render."""

    class _HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler interface
            if self.path in ("/", "/health"):
                body = json.dumps({"status": "ok"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/ping-telegram":
                if telegram is None:
                    result = {"status": "skipped", "reason": "telegram client not attached"}
                    code = 503
                else:
                    result = telegram.send_message(
                        "<b>Affiliate Bot</b>\n\nLive on Render! Telegram ping OK."
                    )
                    code = 200 if result.get("status") == "sent" else 502
                body = json.dumps(result).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            log.debug("health: " + format, *args)

    server = ThreadingHTTPServer((host, port), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, name="health-http", daemon=True)
    thread.start()
    log.info("Health server listening on %s:%s", host, server.server_address[1])
    return server


def start_health_server_from_env(
    telegram: TelegramClient | None = None,
) -> ThreadingHTTPServer | None:
    raw_port = os.environ.get("PORT", "").strip()
    if not raw_port:
        return None
    try:
        port = int(raw_port)
    except ValueError:
        log.warning("Ignoring non-integer PORT=%r", raw_port)
        return None
    if port <= 0:
        return None
    return start_health_server(port, telegram=telegram)


def run_scheduler(settings: Settings) -> None:
    Scheduler(settings).run_forever()


def pending_slots(settings: Settings, repo: Repository, run_date: date) -> list[str]:
    """Slots with no finished job on the given date. Used by validate and doctor commands."""
    data = repo.daily_data(run_date)
    done = {
        row.get("slot")
        for row in data.get("jobs", [])
        if row.get("status") in {"succeeded", "skipped"}
    }
    return [slot for slot in (*SLOTS, "report") if slot not in done]


def next_run_summary(settings: Settings, now: datetime | None = None) -> list[tuple[str, datetime]]:
    moment = now or _now(settings)
    tz = ZoneInfo(settings.timezone)
    plan: list[tuple[str, datetime]] = []
    for offset in (0, 1):
        day = (moment + timedelta(days=offset)).date()
        for slot, slot_time in settings.slot_times.items():
            when = datetime.combine(day, slot_time, tzinfo=tz)
            if when >= moment:
                plan.append((slot, when))
        report_when = datetime.combine(day, settings.report_at, tzinfo=tz)
        if report_when >= moment:
            plan.append(("report", report_when))
    plan.sort(key=lambda item: item[1])
    return plan[:6]
