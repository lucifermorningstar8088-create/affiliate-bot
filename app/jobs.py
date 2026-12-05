import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from app.config import settings
from app.feed import fetch_products
from app.scoring import select_best, current_slot
from app.db import already_posted, save_post, today_posts
from app.video import create_video
from app.publish import publish_all
from app.telegram import send_report

log = logging.getLogger(__name__)

async def run_slot(slot: str):
    log.info("Starting slot %s", slot)
    try:
        products = await fetch_products()
        eligible = []
        for p in products:
            if already_posted(p.external_id):
                continue
            scored = select_best([p], slot)
            if scored:
                eligible.append(scored)
        chosen = max(eligible, key=lambda x: x.score, default=None)
        if not chosen:
            log.warning("No eligible product for slot %s; skipping rather than publishing low-quality content", slot)
            return
        p = chosen.product
        video_path = create_video(p, slot)
        results = await publish_all(video_path, p)
        if settings.dry_run:
            status = "dry_run"
        else:
            statuses = [x.get("status") for x in results]
            status = "published" if statuses and all(s == "published" for s in statuses) else "partial_or_failed"
        save_post(p.external_id, slot, chosen.score, status, video_path, str(p.affiliate_url), str(results))
        log.info("Slot %s complete: %s", slot, results)
    except Exception:
        log.exception("Slot %s failed", slot)

async def daily_report():
    posts = today_posts()
    lines = ["Affiliate Bot daily report", f"Date: {datetime.now(ZoneInfo(settings.timezone)).date()}", f"Posts logged: {len(posts)}"]
    for p in posts:
        lines.append(f"- {p.get('slot')}: {p.get('external_id')} | {p.get('status')} | score={p.get('score')}")
    await send_report("\\n".join(lines))

async def run_now(slot: str | None = None):
    await run_slot(slot or current_slot())
