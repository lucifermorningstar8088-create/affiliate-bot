"""Instagram Reels publishing through the Meta Graph API."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from app.config import Settings
from app.publishers import (
    PermanentPublishError,
    PublishError,
    PublishOutcome,
)
from app.retry import response_error_message, retry_delay

log = logging.getLogger(__name__)


class InstagramPublisher:
    platform = "instagram"

    def __init__(self, settings: Settings):
        self.settings = settings

    @property
    def base_url(self) -> str:
        if not self.settings.meta_graph_api_version:
            raise PermanentPublishError(
                "META_GRAPH_API_VERSION is not set. Use a currently supported version such as v23.0."
            )
        return f"https://graph.facebook.com/{self.settings.meta_graph_api_version}"

    def _require_credentials(self) -> None:
        if not self.settings.meta_access_token or not self.settings.meta_ig_user_id:
            raise PermanentPublishError(
                "Instagram publishing requires META_ACCESS_TOKEN and META_IG_USER_ID"
            )

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=httpx.Timeout(self.settings.http_timeout_seconds, connect=15),
            headers={"User-Agent": self.settings.http_user_agent},
        )

    def _raise_for_meta(self, response: httpx.Response, action: str) -> None:
        if response.status_code < 400:
            return
        message = response_error_message(response, limit=500)
        retryable = response.status_code in (429, 500, 502, 503, 504)
        retry_after = None
        if response.status_code == 429:
            header = response.headers.get("retry-after")
            if header:
                try:
                    retry_after = float(header)
                except ValueError:
                    retry_after = None
        if retryable:
            raise PublishError(
                f"Instagram {action} failed ({response.status_code}): {message}",
                retryable=True,
                retry_after=retry_after,
            )
        raise PermanentPublishError(
            f"Instagram {action} failed ({response.status_code}): {message}"
        )

    def find_existing(self, marker: str) -> PublishOutcome | None:
        if not marker or not self.settings.meta_access_token:
            return None
        self._require_credentials()
        try:
            with self._client() as client:
                response = client.get(
                    f"{self.base_url}/{self.settings.meta_ig_user_id}/media",
                    params={
                        "fields": "id,caption,permalink,timestamp",
                        "limit": 25,
                        "access_token": self.settings.meta_access_token,
                    },
                )
                if response.status_code >= 400:
                    log.warning(
                        "Instagram reconciliation unavailable: %s",
                        response_error_message(response),
                    )
                    return None
                for item in response.json().get("data", []):
                    if marker in (item.get("caption") or ""):
                        media_id = item.get("id", "")
                        log.warning("Found existing Instagram Reel for %s: %s", marker, media_id)
                        return PublishOutcome(
                            platform="instagram",
                            status="published",
                            post_id=media_id,
                            permalink=item.get("permalink") or "",
                            raw={"reconciled": True},
                        )
        except Exception as exc:  # noqa: BLE001
            log.warning("Instagram reconciliation failed: %s", exc)
        return None

    def _create_container(self, video_url: str, caption: str) -> str:
        with self._client() as client:
            response = client.post(
                f"{self.base_url}/{self.settings.meta_ig_user_id}/media",
                data={
                    "media_type": "REELS",
                    "video_url": video_url,
                    "caption": caption,
                    "share_to_feed": "true",
                    "access_token": self.settings.meta_access_token,
                },
            )
        self._raise_for_meta(response, "container creation")
        creation_id = response.json().get("id")
        if not creation_id:
            raise PublishError("Meta did not return a container id", retryable=False)
        return str(creation_id)

    def _wait_for_container(self, creation_id: str) -> None:
        deadline = time.monotonic() + self.settings.meta_publish_timeout_seconds
        delay = 5.0
        while time.monotonic() < deadline:
            with self._client() as client:
                response = client.get(
                    f"{self.base_url}/{creation_id}",
                    params={
                        "fields": "status_code,status",
                        "access_token": self.settings.meta_access_token,
                    },
                )
            self._raise_for_meta(response, "container status")
            payload = response.json()
            code = payload.get("status_code")
            if code == "FINISHED":
                return
            if code == "ERROR":
                raise PermanentPublishError(
                    f"Instagram container failed: {payload.get('status') or 'ERROR'}"
                )
            if code == "EXPIRED":
                raise PublishError("Instagram container expired", retryable=True)
            log.debug("Instagram container %s status=%s", creation_id, code)
            time.sleep(delay)
            delay = min(delay + 2, 15)
        raise PublishError(
            f"Instagram container {creation_id} did not finish within "
            f"{self.settings.meta_publish_timeout_seconds}s",
            retryable=True,
        )

    def _publish_container(self, creation_id: str) -> str:
        with self._client() as client:
            response = client.post(
                f"{self.base_url}/{self.settings.meta_ig_user_id}/media_publish",
                data={
                    "creation_id": creation_id,
                    "access_token": self.settings.meta_access_token,
                },
            )
        self._raise_for_meta(response, "publish")
        media_id = response.json().get("id")
        if not media_id:
            raise PublishError("Meta did not return a media id", retryable=False)
        return str(media_id)

    def _permalink(self, media_id: str) -> str:
        try:
            with self._client() as client:
                response = client.get(
                    f"{self.base_url}/{media_id}",
                    params={
                        "fields": "permalink",
                        "access_token": self.settings.meta_access_token,
                    },
                )
            if response.status_code < 400:
                return response.json().get("permalink") or ""
        except Exception:  # noqa: BLE001 - permalink is cosmetic
            pass
        return ""

    def publish(
        self,
        *,
        video_path: str,
        video_url: str,
        title: str,
        caption: str,
        marker: str,
    ) -> PublishOutcome:
        self._require_credentials()
        if not video_url:
            raise PermanentPublishError(
                "Instagram requires a public video URL; Supabase Storage is not configured"
            )
        if len(caption) > 2200:
            raise PermanentPublishError(
                f"Instagram caption is {len(caption)} characters; limit is 2200"
            )

        attempts = self.settings.max_retries
        for attempt in range(1, attempts + 1):
            existing = self.find_existing(marker) if attempt > 1 else None
            if existing:
                return existing
            try:
                creation_id = self._create_container(video_url, caption)
                self._wait_for_container(creation_id)
                media_id = self._publish_container(creation_id)
                permalink = self._permalink(media_id)
                log.info("Instagram Reel published: %s", media_id)
                return PublishOutcome(
                    platform="instagram",
                    status="published",
                    post_id=media_id,
                    permalink=permalink,
                    raw={"creation_id": creation_id, "media_id": media_id},
                )
            except PermanentPublishError:
                raise
            except PublishError as exc:
                if attempt >= attempts:
                    raise
                delay = exc.retry_after or retry_delay(attempt, self.settings.retry_base_seconds)
                log.warning(
                    "Instagram attempt %s/%s failed (%s). Retrying in %.1fs",
                    attempt,
                    attempts,
                    exc,
                    delay,
                )
                time.sleep(delay)
            except Exception as exc:  # noqa: BLE001
                if attempt >= attempts:
                    raise PublishError(f"Instagram publish failed: {exc}", retryable=True) from exc
                time.sleep(retry_delay(attempt, self.settings.retry_base_seconds))
        raise PublishError("Instagram publish exhausted retries", retryable=True)

    def fetch_insights(self, media_id: str) -> dict[str, Any]:
        groups = (
            ["views", "likes", "comments", "shares", "saved"],
            ["plays", "likes", "comments"],
            ["impressions", "reach", "likes", "comments"],
        )
        last_error = ""
        for metrics in groups:
            try:
                with self._client() as client:
                    response = client.get(
                        f"{self.base_url}/{media_id}/insights",
                        params={
                            "metric": ",".join(metrics),
                            "access_token": self.settings.meta_access_token,
                        },
                    )
                if response.status_code >= 400:
                    last_error = response_error_message(response)
                    continue
                payload = response.json()
                values: dict[str, Any] = {"raw": payload}
                mapping = {
                    "views": "views",
                    "plays": "views",
                    "impressions": "views",
                    "likes": "likes",
                    "comments": "comments",
                    "shares": "shares",
                    "saved": "saves",
                }
                for item in payload.get("data", []):
                    name = item.get("name")
                    total = item.get("total_value", {}).get("value")
                    if total is None:
                        values_list = item.get("values") or []
                        total = values_list[0].get("value") if values_list else None
                    if name in mapping and isinstance(total, (int, float)):
                        values[mapping[name]] = int(total)
                return values
            except Exception as exc:  # noqa: BLE001 - try the next metric group
                last_error = str(exc)
        raise PublishError(f"Instagram insights unavailable: {last_error}")
