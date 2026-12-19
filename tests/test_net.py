"""SSRF, redirect, timeout and response-cap tests. HTTP is always mocked."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app import config, net


@pytest.mark.parametrize(
    "address,safe",
    [
        ("93.184.216.34", True),
        ("8.8.8.8", True),
        ("2606:4700:4700::1111", True),
        ("10.1.2.3", False),
        ("192.168.1.1", False),
        ("172.16.0.1", False),
        ("127.0.0.1", False),
        ("169.254.169.254", False),
        ("0.0.0.0", False),
        ("::1", False),
        ("fd00::1", False),
        ("fe80::1", False),
        ("::ffff:127.0.0.1", False),
        ("100.64.0.1", False),
    ],
)
def test_private_and_loopback_addresses_are_blocked(address, safe):
    assert net.is_safe_ip(address) is safe


def test_client_is_identifiable_and_has_no_cookie_jar():
    client = net.new_client()
    assert client.headers["user-agent"] == config.settings.user_agent
    assert not client.cookies
    assert client.follow_redirects is False


@pytest.mark.asyncio
async def test_plain_fetch(mock_http):
    mock_http.add("https://example.com/jobs/7", text="<h1>Open role</h1>")
    result = await net.fetch("https://example.com/jobs/7")
    assert result.status_code == 200
    assert "Open role" in result.text
    assert result.redirected is False
    assert result.final_url == "https://example.com/jobs/7"


@pytest.mark.asyncio
async def test_redirects_are_followed_but_revalidated_each_hop(mock_http):
    mock_http.add(
        "https://example.com/jobs/7",
        status=302,
        headers={"location": "https://other.example/roles/7"},
    )
    mock_http.add(
        "https://other.example/roles/7",
        status=301,
        headers={"location": "https://final.example/careers/7"},
    )
    mock_http.add("https://final.example/careers/7", text="<h1>Open role</h1>")
    result = await net.fetch("https://example.com/jobs/7")
    assert result.status_code == 200
    assert result.redirected is True
    assert result.final_url == "https://final.example/careers/7"
    assert mock_http.lookups == [
        "example.com",
        "other.example",
        "final.example",
    ]


@pytest.mark.asyncio
async def test_redirect_to_private_ip_is_blocked(mock_http):
    mock_http.add(
        "https://example.com/jobs/7",
        status=302,
        headers={"location": "http://127.0.0.1/admin"},
    )
    with pytest.raises(net.FetchError) as exc:
        await net.fetch("https://example.com/jobs/7")
    assert exc.value.reason == "ssrf_blocked"
    assert len(mock_http.calls) == 1


@pytest.mark.asyncio
async def test_redirect_to_ipv6_loopback_is_blocked(mock_http):
    mock_http.add(
        "https://example.com/jobs/7",
        status=302,
        headers={"location": "http://[::1]/admin"},
    )
    with pytest.raises(net.FetchError) as exc:
        await net.fetch("https://example.com/jobs/7")
    assert exc.value.reason == "ssrf_blocked"
    assert len(mock_http.calls) == 1


@pytest.mark.asyncio
async def test_dns_to_private_address_is_blocked(mock_http):
    mock_http.dns["example.com"] = ["10.0.0.7"]
    mock_http.add("https://example.com/jobs/7", text="open")
    with pytest.raises(net.FetchError) as exc:
        await net.fetch("https://example.com/jobs/7")
    assert exc.value.reason == "ssrf_blocked"
    assert not mock_http.calls


@pytest.mark.asyncio
async def test_redirect_hop_limit_is_three(mock_http):
    for i in range(4):
        mock_http.add(
            f"https://example.com/jobs/{i}",
            status=302,
            headers={"location": f"https://example.com/jobs/{i + 1}"},
        )
    with pytest.raises(net.FetchError) as exc:
        await net.fetch("https://example.com/jobs/0")
    assert exc.value.reason == "too_many_redirects"
    assert len(mock_http.calls) == 4


@pytest.mark.asyncio
async def test_timeout_is_machine_readable(mock_http):
    mock_http.add(
        "https://example.com/jobs/1", error=httpx.ReadTimeout("timed out")
    )
    with pytest.raises(net.FetchError) as exc:
        await net.fetch("https://example.com/jobs/1")
    assert exc.value.reason == "timeout"


@pytest.mark.asyncio
async def test_response_is_capped_at_one_megabyte(mock_http):
    mock_http.add("https://example.com/jobs/1", text="x" * 1_200_000)
    result = await net.fetch("https://example.com/jobs/1")
    assert result.truncated is True
    assert len(result.text) == config.settings.max_response_bytes


@pytest.mark.asyncio
async def test_429_exposes_retry_after_without_retrying(mock_http):
    mock_http.add(
        "https://example.com/jobs/1",
        status=429,
        headers={"retry-after": "42", "content-type": "text/plain"},
        text="slow down",
    )
    result = await net.fetch("https://example.com/jobs/1")
    assert result.status_code == 429
    assert result.retry_after == 42
    assert len(mock_http.calls) == 1


@pytest.mark.asyncio
async def test_ats_fetch_refuses_a_redirect_to_another_host(mock_http):
    mock_http.add(
        "https://api.lever.co/v0/postings/acme/1",
        status=302,
        headers={"location": "https://evil.example/postings/acme/1"},
    )
    with pytest.raises(net.FetchError) as exc:
        await net.fetch(
            "https://api.lever.co/v0/postings/acme/1",
            allowed_host="api.lever.co",
        )
    assert exc.value.reason == "host_not_allowed"
    assert len(mock_http.calls) == 1


@pytest.mark.asyncio
async def test_domain_spacing(mock_http, monkeypatch):
    sleeps: list[float] = []
    now = [0.0]

    def monotonic() -> float:
        return now[0]

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(net.time, "monotonic", monotonic)
    monkeypatch.setattr(net.asyncio, "sleep", sleep)
    monkeypatch.setattr(net, "_domain_last", {})
    monkeypatch.setattr(config.settings, "domain_delay_seconds", 1.0)
    await net._domain_delay("example.com")
    await net._domain_delay("example.com")
    await net._domain_delay("other.example")
    assert sleeps == [1.0, 1.0]
