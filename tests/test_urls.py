"""Validation and normalisation happen before any network call."""
from __future__ import annotations

import pytest

from app.urls import InvalidURLError, normalize_url, source_domain


def test_normalises_host_case_default_port_fragment_and_empty_path():
    assert (
        normalize_url(" HTTPS://Example.COM:443#section ")
        == "https://example.com/"
    )
    assert normalize_url("http://example.com:80/jobs/1?q=a#x") == (
        "http://example.com/jobs/1?q=a"
    )
    assert normalize_url("https://example.com/a/../b") == "https://example.com/a/../b"


@pytest.mark.parametrize(
    "bad,reason",
    [
        ("ftp://example.com/jobs/1", "scheme_not_allowed"),
        ("file:///etc/passwd", "scheme_not_allowed"),
        ("example.com/jobs/1", "scheme_not_allowed"),
        ("https:///jobs/1", "host_missing"),
        ("https://user:pass@example.com/jobs/1", "credentials_not_allowed"),
        ("https://example.com:99999/jobs", "port_not_allowed"),
        ("https://example.com/jobs/" + "a" * 2100, "url_too_long"),
        ("   ", "url_empty"),
    ],
)
def test_invalid_urls_raise_machine_readable_reasons(bad, reason):
    with pytest.raises(InvalidURLError) as exc:
        normalize_url(bad)
    assert exc.value.reason == reason


def test_source_domain_is_lowercase_host_without_port():
    assert source_domain("https://Example.COM:8443/jobs/1") == "example.com"


def test_ipv6_host_is_preserved_with_brackets():
    assert normalize_url("http://[2001:db8::1]:8080/jobs") == (
        "http://[2001:db8::1]:8080/jobs"
    )
