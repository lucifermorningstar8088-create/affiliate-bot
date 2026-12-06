from __future__ import annotations

import pytest

from app.urls import AffiliateUrlError, is_meesho_url, validate_affiliate_url

DOMAINS = ("meesho.com", "meesho.me", "earnkaro.com")


def test_valid_meesho_link_passes_through_unchanged():
    url = "https://www.meesho.com/bottle/p/abc123?utm_source=affiliate&aff_id=42"
    assert validate_affiliate_url(url, DOMAINS) == url


def test_subdomain_is_allowed():
    assert validate_affiliate_url("https://meesho.me/abc", DOMAINS)


def test_foreign_domain_is_rejected():
    with pytest.raises(AffiliateUrlError, match="not in AFFILIATE_ALLOWED_DOMAINS"):
        validate_affiliate_url("https://bit.ly/abc", DOMAINS)


def test_suffix_trick_is_rejected():
    with pytest.raises(AffiliateUrlError):
        validate_affiliate_url("https://notmeesho.com/abc", DOMAINS)


@pytest.mark.parametrize(
    "url",
    [
        "http://www.meesho.com/abc",
        "https://example.com/abc",
        "https://www.meesho.com/YOUR-AFFILIATE-ID",
        "https://www.meesho.com/{link}",
        "",
        "not a url",
    ],
)
def test_bad_links_rejected(url):
    with pytest.raises(AffiliateUrlError):
        validate_affiliate_url(url, DOMAINS)


def test_empty_allowlist_accepts_any_https_host():
    assert validate_affiliate_url("https://shop.example.org/a", ())


def test_meesho_detection():
    assert is_meesho_url("https://www.meesho.com/a")
    assert is_meesho_url("https://meesho.me/a")
    assert not is_meesho_url("https://amazon.in/a")
