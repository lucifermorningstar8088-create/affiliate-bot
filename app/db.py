from functools import lru_cache
from supabase import create_client, Client
from app.config import settings

@lru_cache
def get_db() -> Client:
    if not settings.supabase_url or not settings.supabase_service_role_key:
        raise RuntimeError("Supabase credentials are not configured.")
    return create_client(settings.supabase_url, settings.supabase_service_role_key)

def already_posted(external_id: str, days: int | None = None) -> bool:
    from datetime import datetime, timedelta, timezone
    days = days or settings.product_cooldown_days
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    result = get_db().table("product_posts").select("id").eq("external_id", external_id).gte("created_at", cutoff).limit(1).execute()
    return bool(result.data)

def save_post(external_id: str, slot: str, score: float, status: str, video_path: str = "", affiliate_url: str = "", detail: str = ""):
    row = {"external_id": external_id, "slot": slot, "score": score, "status": status, "video_path": video_path, "affiliate_url": affiliate_url, "detail": detail}
    return get_db().table("product_posts").insert(row).execute()

def today_posts():
    from datetime import date
    result = get_db().table("product_posts").select("*").gte("created_at", date.today().isoformat()).order("created_at").execute()
    return result.data or []
