"""URL validation helpers for affiliate compliance."""

from __future__ import annotations

from urllib.parse import urlparse

PLACEHOLDER_MARKERS = (
    "your-affiliate",
    "your_affiliate",
    "affiliate-link-here",
    "example.com",
    "placeholder",
    "replace-me",
    "{link}",
    "<link>",
)


class AffiliateUrlError(ValueError):
    pass


def validate_affiliate_url(url: str, allowed_domains: tuple[str, ...]) -> str:
    """Return the URL unchanged when it is a usable affiliate URL.

    The bot never adds, removes or rewrites tracking parameters. It only checks
    that the link came from a permitted source and is not a placeholder.
    """
    parsed = urlparse((url or "").strip())
    if parsed.scheme != "https" or not parsed.netloc:
        raise AffiliateUrlError("affiliate_url must be an absolute https URL")

    lowered = url.lower()
    if any(marker in lowered for marker in PLACEHOLDER_MARKERS):
        raise AffiliateUrlError("affiliate_url looks like a placeholder")

    host = (parsed.hostname or "").lower().strip(".")
    if not host:
        raise AffiliateUrlError("affiliate_url has no host")

    if allowed_domains:
        permitted = any(host == domain or host.endswith(f".{domain}") for domain in allowed_domains)
        if not permitted:
            joined = ", ".join(allowed_domains)
            raise AffiliateUrlError(
                f"affiliate_url host {host!r} is not in AFFILIATE_ALLOWED_DOMAINS ({joined})"
            )
    return url


def is_meesho_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "meesho.com" or host.endswith(".meesho.com") or host.endswith("meesho.me")
