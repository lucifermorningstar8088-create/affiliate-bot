"""Daily Telegram report.

The report is built only from rows the pipeline actually wrote. Missing numbers
are printed as "unknown" rather than filled in.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from app.config import Settings
from app.repository import Repository
from app.telegram import TelegramClient, escape

log = logging.getLogger(__name__)

SLOT_ORDER = ("morning", "afternoon", "evening")


def _find(rows: list[dict[str, Any]], job_id: str) -> dict[str, Any] | None:
    for row in rows:
        if str(row.get("job_id")) == str(job_id):
            return row
    return None


def _publication_line(publications: list[dict[str, Any]], job_id: str) -> str:
    parts: list[str] = []
    for platform in ("youtube", "instagram"):
        row = next(
            (
                item
                for item in publications
                if str(item.get("job_id")) == str(job_id)
                and item.get("platform") == platform
            ),
            None,
        )
        if row is None:
            parts.append(f"{platform}: not attempted")
            continue
        status = row.get("status") or "unknown"
        permalink = row.get("permalink") or ""
        if status == "published" and permalink:
            parts.append(f'{platform}: <a href="{escape(permalink)}">published</a>')
        elif status == "published":
            parts.append(f"{platform}: published ({escape(row.get('post_id') or 'id unknown')})")
        elif status in {"failed", "skipped"}:
            error = (row.get("error") or "").strip()
            parts.append(f"{platform}: {status}" + (f" ({escape(error[:120])})" if error else ""))
        else:
            parts.append(f"{platform}: {escape(status)}")
    return " | ".join(parts)


def build_report(
    *,
    settings: Settings,
    repo: Repository,
    run_date: date,
    metrics: dict[str, Any] | None = None,
) -> str:
    data = repo.daily_data(run_date)
    jobs = data.get("jobs") or []
    promotions = data.get("promotions") or []
    publications = data.get("publications") or []
    events = data.get("events") or []
    metrics_rows = data.get("metrics") or []

    header = f"Daily affiliate report, {run_date.strftime('%d %b %Y')}"
    if settings.dry_run:
        header += " (dry run)"
    lines: list[str] = [f"<b>{escape(header)}</b>", ""]

    published = 0
    for slot in SLOT_ORDER:
        job = next((row for row in jobs if row.get("slot") == slot), None)
        if job is None:
            lines.append(f"<b>{slot.title()}</b>: no job recorded")
            lines.append("")
            continue
        promotion = _find(promotions, job.get("id", ""))
        status = job.get("status") or "unknown"
        detail = job.get("detail") or {}
        reason = detail.get("reason") or job.get("last_error") or ""
        if status in {"succeeded", "running"} and promotion:
            published += 1
        lines.append(f"<b>{slot.title()}</b>: {escape(status)}")
        if promotion:
            product_line = (
                f"  product: {escape(promotion.get('external_id') or 'unknown')}"
                f" ({escape(str(promotion.get('category') or 'general'))})"
            )
            lines.append(product_line)
            lines.append(f"  score: {escape(promotion.get('score') or 'unknown')}")
        if status != "skipped":
            lines.append(f"  {_publication_line(publications, job.get('id', ''))}")
        if status in {"skipped", "failed"} and reason:
            lines.append(f"  reason: {escape(reason[:400])}")
        attempts = job.get("attempts")
        if attempts and int(attempts) > 1:
            lines.append(f"  attempts: {escape(attempts)}")
        lines.append("")

    youtube_posts = [row for row in publications if row.get("platform") == "youtube"]
    instagram_posts = [row for row in publications if row.get("platform") == "instagram"]
    likes = sum(int(row.get("likes") or 0) for row in metrics_rows)
    views = sum(int(row.get("views") or 0) for row in metrics_rows)
    lines.append(
        f"<b>Totals</b>: {published} slot(s) published, "
        f"YouTube {len(youtube_posts)}, Instagram {len(instagram_posts)}"
    )
    if metrics_rows:
        lines.append(f"Today's tracked views: {views}, likes: {likes}")
    elif settings.dry_run:
        lines.append("Metrics: not collected in dry run")
    else:
        lines.append("Metrics: unknown (insights not available yet)")

    if metrics and metrics.get("errors"):
        lines.append("")
        lines.append("<b>Metrics warnings</b>")
        for error in metrics["errors"][:3]:
            lines.append(f"- {escape(error[:200])}")

    problems = [event for event in events if event.get("level") in {"warning", "error"}]
    if problems:
        lines.append("")
        lines.append("<b>Warnings and errors</b>")
        for event in problems[:8]:
            stamp = str(event.get("created_at") or "")[:19].replace("T", " ")
            message = event.get("message") or event.get("event") or ""
            lines.append(f"- {escape(stamp)} {escape(message[:220])}")

    if not promotions and not jobs:
        lines.append("")
        lines.append("No slots ran today. Check the feed source and the Render logs.")

    return "\n".join(lines).strip()


def send_daily_report(
    *,
    settings: Settings,
    repo: Repository,
    run_date: date,
    telegram: TelegramClient | None = None,
    metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    telegram = telegram or TelegramClient(settings)
    text = build_report(settings=settings, repo=repo, run_date=run_date, metrics=metrics)
    result = telegram.send_message(text)
    repo.save_report(run_date, {"text": text, "result": result}, sent=result.get("status") == "sent")
    if result.get("status") == "sent":
        log.info("Daily report sent for %s", run_date)
    else:
        log.warning("Daily report not sent for %s: %s", run_date, result)
    return result


def report_due(settings: Settings, run_date: date, now: datetime) -> bool:
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(settings.timezone)
    deadline = datetime.combine(run_date, settings.report_at, tzinfo=tz)
    return deadline <= now <= deadline + timedelta(minutes=settings.report_catchup_minutes)


def today(settings: Settings, now: datetime | None = None) -> date:
    from zoneinfo import ZoneInfo

    moment = now or datetime.now(timezone.utc)
    return moment.astimezone(ZoneInfo(settings.timezone)).date()
