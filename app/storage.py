"""Supabase Storage helpers.

The video bucket must be public because Meta fetches the Reel from a public URL.
The bucket is created by supabase/schema.sql. Uploads use the service-role key
and are never performed from a browser client.
"""

from __future__ import annotations

import logging
import time
from datetime import date
from pathlib import Path

import httpx

from app.config import Settings
from app.retry import is_retryable_http, retry_call

log = logging.getLogger(__name__)


class StorageError(RuntimeError):
    pass


def _client(settings: Settings):
    if not settings.supabase_url or not settings.supabase_service_role_key:
        raise StorageError("Supabase credentials are required for video storage")
    from supabase import create_client

    return create_client(settings.supabase_url, settings.supabase_service_role_key)


def storage_path_for(job_id: str, run_date: date) -> str:
    return f"videos/{run_date.isoformat()}/{job_id}.mp4"


def upload_video(
    local_path: str,
    job_id: str,
    run_date: date,
    settings: Settings,
    *,
    client=None,
) -> tuple[str, str]:
    """Upload the MP4 and return (storage_path, public_url)."""
    path = Path(local_path)
    if not path.is_file():
        raise StorageError(f"Video file does not exist: {local_path}")
    bucket = settings.video_storage_bucket
    object_path = storage_path_for(job_id, run_date)
    data = path.read_bytes()
    storage = (client or _client(settings)).storage.from_(bucket)

    def _upload() -> None:
        storage.upload(
            object_path,
            data,
            {
                "content-type": "video/mp4",
                "cache-control": "public, max-age=31536000",
                "upsert": "true",
            },
        )

    try:
        retry_call(
            _upload,
            attempts=settings.max_retries,
            base_seconds=settings.retry_base_seconds,
            retry_on=is_retryable_http,
            description="Supabase Storage upload",
        )
    except Exception as exc:  # noqa: BLE001 - upload must fail the job clearly
        raise StorageError(f"Video upload failed: {exc}") from exc

    public_url = storage.get_public_url(object_path)
    if isinstance(public_url, dict):
        public_url = public_url.get("publicURL") or public_url.get("publicUrl") or ""
    if not public_url:
        raise StorageError("Supabase did not return a public URL for the video")
    log.info("Video uploaded to %s/%s", bucket, object_path)
    return object_path, public_url


def download_video(
    storage_path: str,
    destination: str | Path,
    settings: Settings,
    *,
    client=None,
) -> Path:
    bucket = settings.video_storage_bucket
    Path(destination).parent.mkdir(parents=True, exist_ok=True)
    storage = (client or _client(settings)).storage.from_(bucket)

    def _download() -> bytes:
        return storage.download(storage_path)

    data = retry_call(
        _download,
        attempts=settings.max_retries,
        base_seconds=settings.retry_base_seconds,
        retry_on=is_retryable_http,
        description="Supabase Storage download",
    )
    if not isinstance(data, (bytes, bytearray)) or len(data) < 10_000:
        raise StorageError("Downloaded video is empty or too small")
    Path(destination).write_bytes(data)
    return Path(destination)


def verify_public_video(url: str, settings: Settings, attempts: int = 6) -> None:
    """Confirm Meta can fetch the MP4 before creating a Reel container."""
    headers = {"User-Agent": settings.http_user_agent}

    def _check() -> None:
        with httpx.Client(timeout=settings.http_timeout_seconds, follow_redirects=True) as client:
            response = client.get(url, headers={**headers, "Range": "bytes=0-1023"})
            if response.status_code not in (200, 206):
                raise httpx.HTTPStatusError(
                    f"Public video URL returned {response.status_code}",
                    request=response.request,
                    response=response,
                )
            content_type = response.headers.get("content-type", "")
            if content_type and "video" not in content_type and "octet-stream" not in content_type:
                raise StorageError(f"Public URL returned unexpected content type: {content_type}")

    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            retry_call(
                _check,
                attempts=2,
                base_seconds=settings.retry_base_seconds,
                retry_on=is_retryable_http,
                description="Public video URL check",
            )
            return
        except Exception as exc:  # noqa: BLE001 - storage propagation can lag
            last_error = exc
            if attempt < attempts:
                time.sleep(min(2 * attempt, 10))
    raise StorageError(f"Video URL is not publicly reachable: {last_error}")
