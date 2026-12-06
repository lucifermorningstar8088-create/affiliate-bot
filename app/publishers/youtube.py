"""YouTube Data API publishing and reconciliation."""

from __future__ import annotations

import logging
import time
from typing import Any

from app.config import Settings
from app.publishers import (
    PermanentPublishError,
    PublishError,
    PublishOutcome,
)
from app.retry import retry_delay

log = logging.getLogger(__name__)


class YouTubePublisher:
    platform = "youtube"

    def __init__(self, settings: Settings):
        self.settings = settings
        self._uploads_playlist: str | None = None

    def _youtube(self):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        if not all(
            [
                self.settings.youtube_client_id,
                self.settings.youtube_client_secret,
                self.settings.youtube_refresh_token,
            ]
        ):
            raise PermanentPublishError(
                "YouTube OAuth credentials are not configured "
                "(YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN)"
            )
        credentials = Credentials(
            token=None,
            refresh_token=self.settings.youtube_refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=self.settings.youtube_client_id,
            client_secret=self.settings.youtube_client_secret,
            scopes=[
                "https://www.googleapis.com/auth/youtube.upload",
                "https://www.googleapis.com/auth/youtube.readonly",
            ],
        )
        try:
            credentials.refresh(Request())
        except Exception as exc:  # noqa: BLE001 - classify auth failure as permanent
            raise PermanentPublishError(f"YouTube OAuth refresh failed: {exc}") from exc
        return build("youtube", "v3", credentials=credentials, cache_discovery=False)

    def _classify(self, exc: Exception) -> PublishError:
        from googleapiclient.errors import HttpError

        if isinstance(exc, HttpError):
            status = getattr(exc.resp, "status", None)
            content = exc.content.decode("utf-8", "replace") if exc.content else str(exc)
            lowered = content.lower()
            permanent_reasons = (
                "quotaexceeded",
                "uploadlimitexceeded",
                "youtube.upload",
                "invalid_grant",
                "unauthorized",
                "forbidden",
            )
            if status in (401, 403) or any(reason in lowered for reason in permanent_reasons):
                return PermanentPublishError(f"YouTube rejected the upload: {content[:400]}")
            retry_after = None
            if status == 429 and exc.resp is not None:
                header = exc.resp.get("retry-after")
                if header:
                    try:
                        retry_after = float(header)
                    except ValueError:
                        retry_after = None
            return PublishError(
                f"YouTube API error {status}: {content[:400]}",
                retryable=status in (429, 500, 502, 503, 504),
                retry_after=retry_after,
            )
        return PublishError(f"YouTube upload failed: {exc}", retryable=True)

    def _channel_uploads_playlist(self, youtube) -> str | None:
        if self._uploads_playlist:
            return self._uploads_playlist
        try:
            response = (
                youtube.channels()
                .list(part="contentDetails", mine=True, maxResults=1)
                .execute()
            )
            items = response.get("items") or []
            if not items:
                return None
            self._uploads_playlist = (
                items[0].get("contentDetails", {})
                .get("relatedPlaylists", {})
                .get("uploads")
            )
            return self._uploads_playlist
        except Exception as exc:  # noqa: BLE001 - reconciliation is best effort
            log.warning("Could not read YouTube uploads playlist: %s", exc)
            return None

    def find_existing(self, marker: str) -> PublishOutcome | None:
        if not marker or not self.settings.youtube_refresh_token:
            return None
        try:
            youtube = self._youtube()
            playlist = self._channel_uploads_playlist(youtube)
            if not playlist:
                return None
            response = (
                youtube.playlistItems()
                .list(part="snippet", playlistId=playlist, maxResults=50)
                .execute()
            )
            for item in response.get("items") or []:
                snippet = item.get("snippet") or {}
                description = snippet.get("description") or ""
                if marker in description:
                    video_id = (snippet.get("resourceId") or {}).get("videoId") or ""
                    if video_id:
                        log.warning("Found existing YouTube upload for %s: %s", marker, video_id)
                        return PublishOutcome(
                            platform="youtube",
                            status="published",
                            post_id=video_id,
                            permalink=f"https://www.youtube.com/watch?v={video_id}",
                            raw={"reconciled": True},
                        )
        except Exception as exc:  # noqa: BLE001
            log.warning("YouTube reconciliation failed: %s", exc)
        return None

    def publish(
        self,
        *,
        video_path: str,
        video_url: str,
        title: str,
        caption: str,
        marker: str,
    ) -> PublishOutcome:
        from googleapiclient.http import MediaFileUpload

        youtube = self._youtube()
        description = caption.strip()
        if marker and marker not in description:
            description = f"{description}\n\nRef: {marker}"
        if len(description) > 4900:
            description = description[:4900]

        tags: list[str] = ["productfinds", "shopping", "shorts", "meesho"]
        body = {
            "snippet": {
                "title": title[:100],
                "description": description,
                "categoryId": self.settings.youtube_category_id,
                "tags": tags,
            },
            "status": {
                "privacyStatus": self.settings.youtube_privacy_status,
                "selfDeclaredMadeForKids": self.settings.youtube_made_for_kids,
                "license": "youtube",
                "embeddable": True,
            },
        }

        attempts = self.settings.max_retries
        for attempt in range(1, attempts + 1):
            existing = self.find_existing(marker) if attempt > 1 else None
            if existing:
                return existing
            try:
                media = MediaFileUpload(
                    video_path,
                    mimetype="video/mp4",
                    resumable=True,
                    chunksize=8 * 1024 * 1024,
                )
                request = youtube.videos().insert(
                    part="snippet,status", body=body, media_body=media
                )
                response: dict[str, Any] | None = None
                while response is None:
                    _, response = request.next_chunk()
                video_id = response.get("id") if response else None
                if not video_id:
                    raise PublishError("YouTube returned no video id", retryable=False)
                log.info("YouTube upload complete: %s", video_id)
                return PublishOutcome(
                    platform="youtube",
                    status="published",
                    post_id=video_id,
                    permalink=f"https://www.youtube.com/watch?v={video_id}",
                    raw={"id": video_id},
                )
            except Exception as exc:  # noqa: BLE001 - classified below
                classified = self._classify(exc)
                if isinstance(classified, PermanentPublishError):
                    raise classified
                if attempt >= attempts:
                    raise classified
                delay = classified.retry_after or retry_delay(attempt, self.settings.retry_base_seconds)
                log.warning(
                    "YouTube attempt %s/%s failed (%s). Retrying in %.1fs",
                    attempt,
                    attempts,
                    classified,
                    delay,
                )
                time.sleep(delay)
        raise PublishError("YouTube upload exhausted retries", retryable=True)

    def fetch_statistics(self, video_ids: list[str]) -> dict[str, dict[str, int]]:
        if not video_ids:
            return {}
        youtube = self._youtube()
        response = (
            youtube.videos()
            .list(part="statistics", id=",".join(video_ids), maxResults=50)
            .execute()
        )
        result: dict[str, dict[str, int]] = {}
        for item in response.get("items") or []:
            statistics = item.get("statistics") or {}
            result[item["id"]] = {
                key: int(value)
                for key, value in statistics.items()
                if str(value).isdigit()
            }
        return result
