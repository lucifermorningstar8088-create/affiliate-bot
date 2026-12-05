import asyncio, logging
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
        # Each slot avoids products posted recently; product history is checked by DB.
        candidates = sorted(products, key=lambda p: p.demand_score + p.trend_score, reverse=True)
        chosen = None
        for p in candidates:
            if already_posted(p.external_id):
                continue
            scored = select_best([p], slot)
            if scored:
                chosen = scored
                break
        if not chosen:
            log.warning("No eligible product for slot %s; skip instead of posting low-quality content", slot)
            return
        p = chosen.product
        video_path = create_video(p, slot)
        results = await publish_all(video_path, p)
        status = "dry_run" if settings.dry_run else ("published" if all(x.get("status") not in ("failed",) for x in results) else "partial")
        save_post(p.external_id, slot, chosen.score, status, video_path, str(p.affiliate_url), str(results))
        log.info("Slot %s complete: %s", slot, results)
    except Exception:
        log.exception("Slot %s failed", slot)

async def daily_report():
    posts = today_posts()
    lines = ["Affiliate Bot daily report", f"Date: {datetime.now(ZoneInfo(settings.timezone)).date()}", f"Posts logged: {len(posts)}"]
    for p in posts:
        lines.append(f"- {p.get('slot')}: {p.get('external_id')} | {p.get('status')} | score={p.get('score')}")
    await send_report("\n".join(lines))

async def run_now(slot: str | None = None):
    await run_slot(slot or current_slot())
