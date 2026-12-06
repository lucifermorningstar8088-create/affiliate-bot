"""Platform publishing adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class PublishError(RuntimeError):
    """A publishing attempt failed."""

    def __init__(self, message: str, *, retryable: bool = False, retry_after: float | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


class PermanentPublishError(PublishError):
    def __init__(self, message: str):
        super().__init__(message, retryable=False)


@dataclass(slots=True)
class PublishOutcome:
    platform: str
    status: str
    post_id: str = ""
    permalink: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


class Publisher(Protocol):
    platform: str

    def find_existing(self, marker: str) -> PublishOutcome | None: ...

    def publish(
        self,
        *,
        video_path: str,
        video_url: str,
        title: str,
        caption: str,
        marker: str,
    ) -> PublishOutcome: ...
