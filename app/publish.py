import asyncio
import httpx
from app.config import settings
from app.models import Product
from app.content import make_caption
from app.db import get_db

def _youtube_upload(video_path: str, product: Product, caption: str) -> dict:
    if not all([settings.youtube_client_id, settings.youtube_client_secret, settings.youtube_refresh_token]):
        raise RuntimeError("YouTube OAuth client ID/secret/refresh token are required.")
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    credentials = Credentials(
        token=None,
        refresh_token=settings.youtube_refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=settings.youtube_client_id,
        client_secret=settings.youtube_client_secret,
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    credentials.refresh(Request())
    youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
    title = product.title[:95]
    description = f"{caption}\\n\\n{settings.affiliate_disclosure}"
    request = youtube.videos().insert(
        part="snippet,status",
        body={
            "snippet": {"title": title, "description": description, "categoryId": "22", "tags": ["productfinds", "shopping", "shorts"]},
            "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
        },
        media_body=MediaFileUpload(video_path, mimetype="video/mp4", resumable=True),
    )
    response = request.execute()
    return {"platform": "youtube", "status": "published", "video_id": response.get("id")}

async def _upload_public_video(video_path: str, key: str) -> str:
    if not settings.supabase_url or not settings.supabase_service_role_key:
        raise RuntimeError("Supabase credentials required for public video hosting for Instagram.")
    bucket = settings.video_storage_bucket
    client = get_db()
    with open(video_path, "rb") as f:
        data = f.read()
    # Create the bucket once in Supabase Storage and make it public, or use a public bucket.
    client.storage.from_(bucket).upload(key, data, {"content-type": "video/mp4", "upsert": "true"})
    return client.storage.from_(bucket).get_public_url(key)

async def _instagram_publish(video_path: str, product: Product, caption: str) -> dict:
    if not settings.meta_access_token or not settings.meta_ig_user_id:
        raise RuntimeError("Meta Graph API access token and Instagram professional account ID are required.")
    if "vXX.X" in settings.meta_graph_api_version:
        raise RuntimeError("Set META_GRAPH_API_VERSION to a currently supported Graph API version.")
    import uuid
    video_url = await _upload_public_video(video_path, f"{product.external_id}-{uuid.uuid4().hex[:10]}.mp4")
    base = f"https://graph.facebook.com/{settings.meta_graph_api_version}"
    async with httpx.AsyncClient(timeout=60) as client:
        create = await client.post(f"{base}/{settings.meta_ig_user_id}/media", data={
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption,
            "share_to_feed": "true",
            "access_token": settings.meta_access_token,
        })
        create.raise_for_status()
        creation_id = create.json().get("id")
        if not creation_id:
            raise RuntimeError(f"Meta media container creation failed: {create.text[:300]}")
        # Meta processes the hosted video asynchronously.
        for _ in range(18):
            status = await client.get(f"{base}/{creation_id}", params={
                "fields": "status_code",
                "access_token": settings.meta_access_token,
            })
            status.raise_for_status()
            code = status.json().get("status_code")
            if code == "FINISHED":
                break
            if code == "ERROR":
                raise RuntimeError("Meta returned ERROR while processing the Reel.")
            await asyncio.sleep(10)
        else:
            raise TimeoutError("Instagram Reel processing timed out.")
        publish = await client.post(f"{base}/{settings.meta_ig_user_id}/media_publish", data={
            "creation_id": creation_id,
            "access_token": settings.meta_access_token,
        })
        publish.raise_for_status()
        return {"platform": "instagram", "status": "published", "media_id": publish.json().get("id")}

async def publish_youtube(video_path: str, product: Product, caption: str) -> dict:
    if settings.dry_run:
        return {"platform": "youtube", "status": "dry_run", "caption": caption}
    return await asyncio.to_thread(_youtube_upload, video_path, product, caption)

async def publish_instagram(video_path: str, product: Product, caption: str) -> dict:
    if settings.dry_run:
        return {"platform": "instagram", "status": "dry_run", "caption": caption}
    return await _instagram_publish(video_path, product, caption)

async def publish_all(video_path: str, product: Product) -> list[dict]:
    caption = make_caption(product, settings.affiliate_disclosure)
    results = []
    for fn in (publish_youtube, publish_instagram):
        try:
            results.append(await fn(video_path, product, caption))
        except Exception as e:
            results.append({"platform": fn.__name__, "status": "failed", "error": str(e)})
    return results
