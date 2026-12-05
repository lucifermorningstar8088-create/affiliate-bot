import httpx
from app.config import settings
from app.models import Product
from app.content import make_caption

async def publish_youtube(video_path: str, product: Product, caption: str) -> dict:
    if settings.dry_run:
        return {"platform": "youtube", "status": "dry_run", "caption": caption}
    raise RuntimeError("YouTube upload requires OAuth token refresh + resumable upload implementation and channel authorization. Not enabled until configured.")

async def publish_instagram(video_path: str, product: Product, caption: str) -> dict:
    if settings.dry_run:
        return {"platform": "instagram", "status": "dry_run", "caption": caption}
    if not settings.meta_access_token or not settings.meta_ig_user_id:
        raise RuntimeError("Meta Graph API credentials are missing.")
    # Meta Reels publishing requires a publicly reachable video URL.
    raise RuntimeError("Configure a public video storage URL and complete Meta Reels container/publish flow before enabling live publishing.")

async def publish_all(video_path: str, product: Product) -> list[dict]:
    caption = make_caption(product, settings.affiliate_disclosure)
    results = []
    for fn in (publish_youtube, publish_instagram):
        try:
            results.append(await fn(video_path, product, caption))
        except Exception as e:
            results.append({"platform": fn.__name__, "status": "failed", "error": str(e)})
    return results
