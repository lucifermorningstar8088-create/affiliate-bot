"""Repository layer.

Supabase is the production store. The in-memory implementation mirrors the same
locking and cooldown rules so selection and duplicate prevention can be tested
without a live database.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Protocol

from app.config import Settings
from app.models import (
    Candidate,
    Job,
    JobStatus,
    Product,
    Promotion,
    Publication,
    VideoAsset,
)

log = logging.getLogger(__name__)


class ProductBlocked(RuntimeError):
    """Raised when cooldown or same-day rules block a product."""


class RepositoryError(RuntimeError):
    pass


def _first(data: Any) -> dict[str, Any] | None:
    if isinstance(data, list):
        return data[0] if data else None
    if isinstance(data, dict):
        return data
    return None


def _iso(value: datetime | date | None) -> str | None:
    if value is None:
        return None
    return value.isoformat()


def _job_from_row(row: dict[str, Any]) -> Job:
    run_date = row.get("run_date")
    if isinstance(run_date, str):
        run_date = date.fromisoformat(run_date)
    return Job(
        id=str(row["id"]),
        run_date=run_date,
        slot=row["slot"],
        status=row["status"],
        attempts=int(row.get("attempts") or 0),
        detail=row.get("detail") or {},
        last_error=row.get("last_error") or "",
    )


def _promotion_from_row(row: dict[str, Any]) -> Promotion:
    run_date = row.get("run_date")
    if isinstance(run_date, str):
        run_date = date.fromisoformat(run_date)
    return Promotion(
        id=str(row["id"]),
        job_id=str(row["job_id"]),
        external_id=row["external_id"],
        run_date=run_date,
        slot=row["slot"],
        status=row["status"],
        score=float(row.get("score") or 0),
        category=row.get("category") or "",
        script=row.get("script") or "",
        caption=row.get("caption") or "",
        detail=row.get("detail") or {},
    )


def _publication_from_row(row: dict[str, Any]) -> Publication:
    return Publication(
        platform=row["platform"],
        status=row["status"],
        post_id=row.get("post_id") or "",
        permalink=row.get("permalink") or "",
        error=row.get("error") or "",
        attempt_count=int(row.get("attempt_count") or 0),
    )


class Repository(Protocol):
    def upsert_products(self, products: list[Product]) -> int: ...
    def load_catalog(self, limit: int = 5000) -> list[Product]: ...
    def record_research(
        self, candidates: list[Candidate], run_date: date, slot: str
    ) -> None: ...
    def record_feed_import(
        self, source: str, item_count: int, accepted_count: int, errors: list[dict[str, str]]
    ) -> None: ...
    def claim_job(self, run_date: date, slot: str, worker_id: str) -> Job | None: ...
    def heartbeat_job(self, job_id: str, worker_id: str) -> bool: ...
    def finish_job(self, job_id: str, status: str, detail: dict[str, Any] | None = None) -> None: ...
    def fail_job(self, job_id: str, error: str, retry_seconds: int) -> None: ...
    def add_event(
        self, job_id: str, level: str, event: str, message: str = "", data: dict | None = None
    ) -> None: ...
    def start_promotion(
        self, job_id: str, candidate: Candidate, run_date: date, slot: str
    ) -> Promotion: ...
    def update_promotion(self, job_id: str, fields: dict[str, Any]) -> None: ...
    def get_promotion(self, job_id: str) -> Promotion | None: ...
    def recent_promoted_ids(self, days: int) -> set[str]: ...
    def category_usage(self, days: int) -> dict[str, int]: ...
    def recent_scripts(self, limit: int = 30) -> list[str]: ...
    def save_video(self, asset: VideoAsset) -> None: ...
    def get_video(self, job_id: str) -> VideoAsset | None: ...
    def begin_publication(self, job_id: str, platform: str) -> Publication: ...
    def finish_publication(
        self,
        job_id: str,
        platform: str,
        status: str,
        post_id: str = "",
        permalink: str = "",
        error: str = "",
        raw: dict | None = None,
    ) -> Publication: ...
    def get_publication(self, job_id: str, platform: str) -> Publication | None: ...
    def save_metrics(
        self, publication_id: str, collected_on: date, payload: dict[str, Any]
    ) -> None: ...
    def metrics_candidates(self, days: int = 7) -> list[dict[str, Any]]: ...
    def daily_data(self, run_date: date) -> dict[str, Any]: ...
    def save_report(self, run_date: date, payload: dict[str, Any], sent: bool) -> None: ...
    def health(self) -> dict[str, Any]: ...


# ---------------------------------------------------------------------------
# Supabase
# ---------------------------------------------------------------------------


@dataclass
class SupabaseRepository:
    settings: Settings
    _client: Any = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.settings.supabase_url or not self.settings.supabase_service_role_key:
            raise RepositoryError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required")
        from supabase import create_client

        self._client = create_client(
            self.settings.supabase_url, self.settings.supabase_service_role_key
        )

    @property
    def client(self) -> Any:
        return self._client

    def _rpc(self, name: str, params: dict[str, Any]) -> Any:
        from postgrest.exceptions import APIError

        try:
            return self._client.rpc(name, params).execute()
        except APIError as exc:
            message = getattr(exc, "message", None) or str(exc)
            if "COOLDOWN_ACTIVE" in message:
                raise ProductBlocked("product cooldown is active") from exc
            if "ALREADY_TODAY" in message:
                raise ProductBlocked("product already promoted today") from exc
            raise

    def upsert_products(self, products: list[Product]) -> int:
        if not products:
            return 0
        rows = []
        for product in products:
            rows.append(
                {
                    "external_id": product.external_id,
                    "title": product.title,
                    "url": product.url,
                    "affiliate_url": product.affiliate_url,
                    "image_urls": product.image_urls,
                    "price": product.price,
                    "currency": product.currency,
                    "rating": product.rating,
                    "review_count": product.review_count,
                    "category": product.category,
                    "tags": product.tags,
                    "description": product.description,
                    "available": product.available,
                    "demand_score": product.demand_score,
                    "trend_score": product.trend_score,
                    "competition_score": product.competition_score,
                    "commission_rate": product.commission_rate,
                    "signal_sources": product.signal_sources,
                    "observed_at": _iso(product.observed_at),
                    "source": product.source,
                    "is_sample": product.is_sample,
                    "content_hash": product.content_hash(),
                    "raw": product.raw,
                    "last_seen_at": datetime.now(timezone.utc).isoformat(),
                }
            )
        for start in range(0, len(rows), 200):
            chunk = rows[start : start + 200]
            self.client.table("products").upsert(chunk, on_conflict="external_id").execute()
        return len(rows)

    def load_catalog(self, limit: int = 5000) -> list[Product]:
        response = (
            self.client.table("products")
            .select("*")
            .order("last_seen_at", desc=True)
            .limit(limit)
            .execute()
        )
        products: list[Product] = []
        for row in response.data or []:
            try:
                row["image_urls"] = row.get("image_urls") or []
                row["tags"] = row.get("tags") or []
                row["raw"] = row.get("raw") or {}
                products.append(Product.model_validate(row))
            except Exception as exc:  # noqa: BLE001
                log.warning("Skipping invalid product row %s: %s", row.get("external_id"), exc)
        return products

    def record_research(self, candidates: list[Candidate], run_date: date, slot: str) -> None:
        if not candidates:
            return
        rows = [
            {
                "external_id": candidate.product.external_id,
                "run_date": run_date.isoformat(),
                "slot": slot,
                "score": candidate.score,
                "eligible": candidate.eligible,
                "components": candidate.components,
                "reasons": candidate.reasons,
                "warnings": candidate.warnings + candidate.blockers,
                "use_cases": candidate.use_cases,
            }
            for candidate in candidates
        ]
        for start in range(0, len(rows), 200):
            self.client.table("product_research").insert(rows[start : start + 200]).execute()

    def record_feed_import(
        self, source: str, item_count: int, accepted_count: int, errors: list[dict[str, str]]
    ) -> None:
        self.client.table("feed_imports").insert(
            {
                "source": source[:500],
                "item_count": item_count,
                "accepted_count": accepted_count,
                "rejected_count": len(errors),
                "errors": errors[:50],
            }
        ).execute()

    def claim_job(self, run_date: date, slot: str, worker_id: str) -> Job | None:
        response = self._rpc(
            "claim_job",
            {
                "p_run_date": run_date.isoformat(),
                "p_slot": slot,
                "p_worker": worker_id,
                "p_lock_seconds": self.settings.job_lock_seconds,
                "p_max_attempts": self.settings.max_job_attempts,
            },
        )
        row = _first(response.data)
        return _job_from_row(row) if row else None

    def heartbeat_job(self, job_id: str, worker_id: str) -> bool:
        response = self._rpc(
            "heartbeat_job",
            {
                "p_job_id": job_id,
                "p_worker": worker_id,
                "p_lock_seconds": self.settings.job_lock_seconds,
            },
        )
        return bool(response.data)

    def finish_job(self, job_id: str, status: str, detail: dict[str, Any] | None = None) -> None:
        self._rpc(
            "finish_job",
            {"p_job_id": job_id, "p_status": status, "p_detail": detail or {}},
        )

    def fail_job(self, job_id: str, error: str, retry_seconds: int) -> None:
        self._rpc(
            "fail_job",
            {
                "p_job_id": job_id,
                "p_error": error[:2000],
                "p_retry_seconds": retry_seconds,
            },
        )

    def add_event(
        self, job_id: str, level: str, event: str, message: str = "", data: dict | None = None
    ) -> None:
        try:
            self.client.table("job_events").insert(
                {
                    "job_id": job_id,
                    "level": level,
                    "event": event[:200],
                    "message": message[:2000],
                    "data": data or {},
                }
            ).execute()
        except Exception:  # noqa: BLE001 - events must never break the pipeline
            log.exception("Could not record job event %s", event)

    def start_promotion(
        self, job_id: str, candidate: Candidate, run_date: date, slot: str
    ) -> Promotion:
        response = self._rpc(
            "start_promotion",
            {
                "p_job_id": job_id,
                "p_external_id": candidate.product.external_id,
                "p_slot": slot,
                "p_run_date": run_date.isoformat(),
                "p_score": candidate.score,
                "p_category": candidate.product.category,
                "p_cooldown_days": self.settings.product_cooldown_days,
            },
        )
        row = _first(response.data)
        if not row:
            raise RepositoryError("start_promotion returned no row")
        return _promotion_from_row(row)

    def update_promotion(self, job_id: str, fields: dict[str, Any]) -> None:
        payload = {key: value for key, value in fields.items() if value is not None}
        payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        self.client.table("promotions").update(payload).eq("job_id", job_id).execute()

    def get_promotion(self, job_id: str) -> Promotion | None:
        response = (
            self.client.table("promotions")
            .select("*")
            .eq("job_id", job_id)
            .limit(1)
            .execute()
        )
        row = _first(response.data)
        return _promotion_from_row(row) if row else None

    def _promotions_since(self, days: int) -> list[dict[str, Any]]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        response = (
            self.client.table("promotions")
            .select("external_id,category,status,created_at,script")
            .gte("created_at", cutoff)
            .order("created_at", desc=True)
            .limit(5000)
            .execute()
        )
        return response.data or []

    def recent_promoted_ids(self, days: int) -> set[str]:
        return {
            row["external_id"]
            for row in self._promotions_since(days)
            if row.get("status") not in {"failed", "skipped", "dry_run"}
        }

    def category_usage(self, days: int) -> dict[str, int]:
        usage: dict[str, int] = {}
        for row in self._promotions_since(days):
            if row.get("status") in {"failed", "skipped", "dry_run"}:
                continue
            category = row.get("category") or "general"
            usage[category] = usage.get(category, 0) + 1
        return usage

    def recent_scripts(self, limit: int = 30) -> list[str]:
        response = (
            self.client.table("promotions")
            .select("script")
            .neq("script", "")
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
        )
        return [row["script"] for row in response.data or [] if row.get("script")]

    def save_video(self, asset: VideoAsset) -> None:
        self.client.table("videos").upsert(
            {
                "job_id": asset.job_id,
                "storage_path": asset.storage_path,
                "public_url": asset.public_url,
                "duration": asset.duration,
                "width": asset.width,
                "height": asset.height,
                "fps": asset.fps,
                "size_bytes": asset.size_bytes,
                "checksum": asset.checksum,
            },
            on_conflict="job_id",
        ).execute()

    def get_video(self, job_id: str) -> VideoAsset | None:
        response = (
            self.client.table("videos").select("*").eq("job_id", job_id).limit(1).execute()
        )
        row = _first(response.data)
        if not row:
            return None
        return VideoAsset(
            job_id=str(row["job_id"]),
            storage_path=row["storage_path"],
            public_url=row.get("public_url") or "",
            duration=float(row["duration"]),
            width=int(row["width"]),
            height=int(row["height"]),
            fps=float(row["fps"]),
            size_bytes=int(row["size_bytes"]),
            checksum=row.get("checksum") or "",
        )

    def begin_publication(self, job_id: str, platform: str) -> Publication:
        response = self._rpc(
            "begin_publication", {"p_job_id": job_id, "p_platform": platform}
        )
        row = _first(response.data)
        if not row:
            raise RepositoryError("begin_publication returned no row")
        return _publication_from_row(row)

    def finish_publication(
        self,
        job_id: str,
        platform: str,
        status: str,
        post_id: str = "",
        permalink: str = "",
        error: str = "",
        raw: dict | None = None,
    ) -> Publication:
        response = self._rpc(
            "finish_publication",
            {
                "p_job_id": job_id,
                "p_platform": platform,
                "p_status": status,
                "p_post_id": post_id,
                "p_permalink": permalink,
                "p_error": error,
                "p_raw": raw or {},
            },
        )
        row = _first(response.data)
        if not row:
            raise RepositoryError("finish_publication returned no row")
        return _publication_from_row(row)

    def get_publication(self, job_id: str, platform: str) -> Publication | None:
        response = (
            self.client.table("publications")
            .select("*")
            .eq("job_id", job_id)
            .eq("platform", platform)
            .limit(1)
            .execute()
        )
        row = _first(response.data)
        return _publication_from_row(row) if row else None

    def save_metrics(
        self, publication_id: str, collected_on: date, payload: dict[str, Any]
    ) -> None:
        row = {
            "publication_id": publication_id,
            "collected_on": collected_on.isoformat(),
            "views": payload.get("views"),
            "likes": payload.get("likes"),
            "comments": payload.get("comments"),
            "shares": payload.get("shares"),
            "saves": payload.get("saves"),
            "raw": payload.get("raw") or {},
        }
        self.client.table("metrics").upsert(
            row, on_conflict="publication_id,collected_on"
        ).execute()

    def metrics_candidates(self, days: int = 7) -> list[dict[str, Any]]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        response = (
            self.client.table("publications")
            .select("id,platform,post_id,status,created_at")
            .eq("status", "published")
            .neq("post_id", "")
            .gte("created_at", cutoff)
            .order("created_at", desc=True)
            .limit(200)
            .execute()
        )
        return response.data or []

    def daily_data(self, run_date: date) -> dict[str, Any]:
        jobs_response = (
            self.client.table("jobs")
            .select("*")
            .eq("run_date", run_date.isoformat())
            .order("slot")
            .execute()
        )
        jobs = jobs_response.data or []
        promotions_response = (
            self.client.table("promotions")
            .select("*")
            .eq("run_date", run_date.isoformat())
            .order("created_at")
            .execute()
        )
        promotions = promotions_response.data or []
        job_ids = [row["id"] for row in jobs]
        publications: list[dict] = []
        events: list[dict] = []
        if job_ids:
            publications = (
                self.client.table("publications")
                .select("*")
                .in_("job_id", job_ids)
                .execute()
            ).data or []
            events = (
                self.client.table("job_events")
                .select("*")
                .in_("job_id", job_ids)
                .in_("level", ["warning", "error"])
                .order("created_at")
                .limit(200)
                .execute()
            ).data or []
        metrics = (
            self.client.table("metrics")
            .select("*")
            .eq("collected_on", run_date.isoformat())
            .limit(500)
            .execute()
        ).data or []
        videos: list[dict] = []
        if job_ids:
            videos = (
                self.client.table("videos")
                .select("job_id,public_url,duration,size_bytes")
                .in_("job_id", job_ids)
                .execute()
            ).data or []
        return {
            "jobs": jobs,
            "promotions": promotions,
            "publications": publications,
            "events": events,
            "metrics": metrics,
            "videos": videos,
        }

    def save_report(self, run_date: date, payload: dict[str, Any], sent: bool) -> None:
        self.client.table("daily_reports").upsert(
            {
                "run_date": run_date.isoformat(),
                "payload": payload,
                "sent_at": datetime.now(timezone.utc).isoformat() if sent else None,
            },
            on_conflict="run_date",
        ).execute()

    def health(self) -> dict[str, Any]:
        response = self._rpc("schema_status", {})
        return response.data if isinstance(response.data, dict) else {"raw": response.data}


# ---------------------------------------------------------------------------
# In-memory
# ---------------------------------------------------------------------------


@dataclass
class InMemoryRepository:
    settings: Settings
    now: Any = field(default=lambda: datetime.now(timezone.utc))
    products: dict[str, Product] = field(default_factory=dict)
    jobs: dict[tuple[date, str], Job] = field(default_factory=dict)
    job_locks: dict[str, tuple[str, datetime]] = field(default_factory=dict)
    job_retry_after: dict[str, datetime] = field(default_factory=dict)
    promotions: dict[str, Promotion] = field(default_factory=dict)
    promotion_rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    videos: dict[str, VideoAsset] = field(default_factory=dict)
    publications: dict[tuple[str, str], Publication] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    metrics: list[dict[str, Any]] = field(default_factory=list)
    reports: dict[date, dict[str, Any]] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def upsert_products(self, products: list[Product]) -> int:
        with self._lock:
            for product in products:
                self.products[product.external_id] = product
        return len(products)

    def load_catalog(self, limit: int = 5000) -> list[Product]:
        with self._lock:
            return list(self.products.values())[:limit]

    def record_research(
        self, candidates: list[Candidate], run_date: date, slot: str
    ) -> None:
        return None

    def record_feed_import(
        self, source: str, item_count: int, accepted_count: int, errors: list[dict[str, str]]
    ) -> None:
        return None

    def claim_job(self, run_date: date, slot: str, worker_id: str) -> Job | None:
        with self._lock:
            key = (run_date, slot)
            job = self.jobs.get(key)
            if job is None:
                job = Job(
                    id=f"job-{run_date.isoformat()}-{slot}",
                    run_date=run_date,
                    slot=slot,
                    status=JobStatus.QUEUED,
                    attempts=0,
                )
                self.jobs[key] = job
            if job.status in {JobStatus.SUCCEEDED, JobStatus.SKIPPED}:
                return None
            now = self.now()
            lock = self.job_locks.get(job.id)
            if job.status == JobStatus.RUNNING and lock and lock[1] > now:
                return None
            if job.attempts >= self.settings.max_job_attempts:
                return None
            retry_after = self.job_retry_after.get(job.id)
            if retry_after and retry_after > now:
                return None
            job.status = JobStatus.RUNNING
            job.attempts += 1
            self.job_locks[job.id] = (worker_id, now + timedelta(seconds=self.settings.job_lock_seconds))
            self.job_retry_after.pop(job.id, None)
            return Job(
                id=job.id,
                run_date=job.run_date,
                slot=job.slot,
                status=job.status,
                attempts=job.attempts,
                detail=dict(job.detail),
                last_error=job.last_error,
            )

    def heartbeat_job(self, job_id: str, worker_id: str) -> bool:
        with self._lock:
            lock = self.job_locks.get(job_id)
            if not lock or lock[0] != worker_id:
                return False
            self.job_locks[job_id] = (
                worker_id,
                self.now() + timedelta(seconds=self.settings.job_lock_seconds),
            )
            return True

    def finish_job(self, job_id: str, status: str, detail: dict[str, Any] | None = None) -> None:
        with self._lock:
            for job in self.jobs.values():
                if job.id == job_id:
                    job.status = status
                    job.detail.update(detail or {})
                    self.job_locks.pop(job_id, None)
                    self.job_retry_after.pop(job_id, None)
                    return
        raise RepositoryError(f"Job not found: {job_id}")

    def fail_job(self, job_id: str, error: str, retry_seconds: int) -> None:
        with self._lock:
            for job in self.jobs.values():
                if job.id == job_id:
                    job.status = JobStatus.FAILED
                    job.last_error = error[:2000]
                    self.job_locks.pop(job_id, None)
                    self.job_retry_after[job_id] = self.now() + timedelta(
                        seconds=retry_seconds
                    )
                    return
        raise RepositoryError(f"Job not found: {job_id}")

    def add_event(
        self, job_id: str, level: str, event: str, message: str = "", data: dict | None = None
    ) -> None:
        with self._lock:
            self.events.append(
                {
                    "job_id": job_id,
                    "level": level,
                    "event": event,
                    "message": message,
                    "data": data or {},
                    "created_at": self.now().isoformat(),
                }
            )

    def start_promotion(
        self, job_id: str, candidate: Candidate, run_date: date, slot: str
    ) -> Promotion:
        with self._lock:
            existing = self.promotions.get(job_id)
            if existing:
                existing.status = "selected"
                return existing
            now = self.now()
            cutoff = now - timedelta(days=self.settings.product_cooldown_days)
            for promotion in self.promotions.values():
                if (
                    promotion.external_id == candidate.product.external_id
                    and promotion.status not in {"failed", "skipped", "dry_run"}
                    and promotion.run_date == run_date
                ):
                    raise ProductBlocked("product already promoted today")
                created = self.promotion_rows.get(promotion.id, {}).get("created_at_dt", cutoff)
                if (
                    promotion.external_id == candidate.product.external_id
                    and promotion.status not in {"failed", "skipped", "dry_run"}
                    and created > cutoff
                ):
                    raise ProductBlocked("product cooldown is active")
            promotion = Promotion(
                id=f"promo-{job_id}-{candidate.product.external_id}",
                job_id=job_id,
                external_id=candidate.product.external_id,
                run_date=run_date,
                slot=slot,
                status="selected",
                score=candidate.score,
                category=candidate.product.category,
            )
            self.promotions[job_id] = promotion
            self.promotion_rows[promotion.id] = {"created_at_dt": now}
            return promotion

    def update_promotion(self, job_id: str, fields: dict[str, Any]) -> None:
        with self._lock:
            promotion = self.promotions.get(job_id)
            if not promotion:
                raise RepositoryError(f"Promotion not found for job {job_id}")
            for key, value in fields.items():
                if hasattr(promotion, key) and value is not None:
                    setattr(promotion, key, value)

    def get_promotion(self, job_id: str) -> Promotion | None:
        with self._lock:
            return self.promotions.get(job_id)

    def recent_promoted_ids(self, days: int) -> set[str]:
        with self._lock:
            cutoff = self.now() - timedelta(days=days)
            return {
                promotion.external_id
                for promotion in self.promotions.values()
                if promotion.status not in {"failed", "skipped", "dry_run"}
                and self.promotion_rows.get(promotion.id, {}).get("created_at_dt", cutoff) > cutoff
            }

    def category_usage(self, days: int) -> dict[str, int]:
        with self._lock:
            cutoff = self.now() - timedelta(days=days)
            usage: dict[str, int] = {}
            for promotion in self.promotions.values():
                if promotion.status in {"failed", "skipped", "dry_run"}:
                    continue
                created = self.promotion_rows.get(promotion.id, {}).get("created_at_dt", cutoff)
                if created > cutoff:
                    category = promotion.category or "general"
                    usage[category] = usage.get(category, 0) + 1
            return usage

    def recent_scripts(self, limit: int = 30) -> list[str]:
        with self._lock:
            scripts = [
                promotion.script for promotion in self.promotions.values() if promotion.script
            ]
        return scripts[-limit:]

    def save_video(self, asset: VideoAsset) -> None:
        with self._lock:
            self.videos[asset.job_id] = asset

    def get_video(self, job_id: str) -> VideoAsset | None:
        with self._lock:
            return self.videos.get(job_id)

    def begin_publication(self, job_id: str, platform: str) -> Publication:
        with self._lock:
            key = (job_id, platform)
            publication = self.publications.get(key)
            if publication is None:
                publication = Publication(platform=platform, status="pending", attempt_count=1)
                self.publications[key] = publication
            else:
                publication.attempt_count += 1
                if publication.status != "published":
                    publication.status = "pending"
                    publication.error = ""
            return replace(publication)

    def finish_publication(
        self,
        job_id: str,
        platform: str,
        status: str,
        post_id: str = "",
        permalink: str = "",
        error: str = "",
        raw: dict | None = None,
    ) -> Publication:
        with self._lock:
            key = (job_id, platform)
            publication = self.publications.get(key)
            if publication is None:
                publication = Publication(platform=platform, status="pending", attempt_count=1)
                self.publications[key] = publication
            if publication.status != "published":
                publication.status = status
                publication.post_id = post_id
                publication.permalink = permalink
                publication.error = error[:2000]
            return replace(publication)

    def get_publication(self, job_id: str, platform: str) -> Publication | None:
        with self._lock:
            publication = self.publications.get((job_id, platform))
            return replace(publication) if publication else None

    def save_metrics(
        self, publication_id: str, collected_on: date, payload: dict[str, Any]
    ) -> None:
        with self._lock:
            self.metrics.append(
                {
                    "publication_id": publication_id,
                    "collected_on": collected_on.isoformat(),
                    **payload,
                }
            )

    def metrics_candidates(self, days: int = 7) -> list[dict[str, Any]]:
        with self._lock:
            rows: list[dict[str, Any]] = []
            for (job_id, platform), publication in self.publications.items():
                if publication.status == "published" and publication.post_id:
                    rows.append(
                        {
                            "id": f"{job_id}:{platform}",
                            "platform": platform,
                            "post_id": publication.post_id,
                            "status": publication.status,
                        }
                    )
            return rows

    def daily_data(self, run_date: date) -> dict[str, Any]:
        with self._lock:
            jobs = [
                {
                    "id": job.id,
                    "run_date": job.run_date.isoformat(),
                    "slot": job.slot,
                    "status": job.status,
                    "attempts": job.attempts,
                    "last_error": job.last_error,
                    "detail": job.detail,
                }
                for job in self.jobs.values()
                if job.run_date == run_date
            ]
            promotions = [
                {
                    "job_id": promotion.job_id,
                    "external_id": promotion.external_id,
                    "slot": promotion.slot,
                    "status": promotion.status,
                    "score": promotion.score,
                    "category": promotion.category,
                    "script": promotion.script,
                    "caption": promotion.caption,
                }
                for promotion in self.promotions.values()
                if promotion.run_date == run_date
            ]
            publications = [
                {
                    "job_id": job_id,
                    "platform": publication.platform,
                    "status": publication.status,
                    "post_id": publication.post_id,
                    "permalink": publication.permalink,
                    "error": publication.error,
                    "attempt_count": publication.attempt_count,
                }
                for (job_id, _), publication in self.publications.items()
                if any(row["id"] == job_id for row in jobs)
            ]
            events = [
                event
                for event in self.events
                if event["level"] in {"warning", "error"}
                and any(row["id"] == event["job_id"] for row in jobs)
            ]
            return {
                "jobs": jobs,
                "promotions": promotions,
                "publications": publications,
                "events": events,
                "metrics": [
                    metric
                    for metric in self.metrics
                    if metric.get("collected_on") == run_date.isoformat()
                ],
                "videos": [
                    {
                        "job_id": asset.job_id,
                        "public_url": asset.public_url,
                        "duration": asset.duration,
                        "size_bytes": asset.size_bytes,
                    }
                    for asset in self.videos.values()
                    if any(row["id"] == asset.job_id for row in jobs)
                ],
            }

    def save_report(self, run_date: date, payload: dict[str, Any], sent: bool) -> None:
        with self._lock:
            self.reports[run_date] = {"payload": payload, "sent": sent}

    def health(self) -> dict[str, Any]:
        return {"tables": {"memory": True}, "functions": {"memory": True}}


def make_repository(settings: Settings) -> Repository:
    if settings.database_mode == "memory":
        log.warning("DATABASE_MODE=memory: state is not persistent and must not be used live")
        return InMemoryRepository(settings)
    return SupabaseRepository(settings)
