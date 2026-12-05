import logging
from fastapi import FastAPI
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from app.config import settings
from app.jobs import run_slot, daily_report

logging.basicConfig(level=logging.INFO)
app = FastAPI(title="Affiliate Bot", version="0.1.0")
scheduler = AsyncIOScheduler(timezone=settings.timezone)

def add_job(job, time_value: str, job_id: str):
    hour, minute = map(int, time_value.split(":"))
    scheduler.add_job(job, CronTrigger(hour=hour, minute=minute, timezone=settings.timezone), id=job_id, replace_existing=True)

@app.on_event("startup")
async def startup():
    if settings.app_env == "production":
        add_job(lambda: run_slot("morning"), settings.morning_time, "morning")
        add_job(lambda: run_slot("noon"), settings.noon_time, "noon")
        add_job(lambda: run_slot("evening"), settings.evening_time, "evening")
        add_job(daily_report, settings.report_time, "daily-report")
        scheduler.start()

@app.on_event("shutdown")
async def shutdown():
    if scheduler.running:
        scheduler.shutdown(wait=False)

@app.get("/health")
async def health():
    return {"status": "ok", "app": "affiliate-bot", "dry_run": settings.dry_run, "scheduler_running": scheduler.running}
