"""SSRF-safe read-only HTTP fetching for public job pages and ATS APIs.

Every request (including each redirect hop) is preceded by DNS resolution and an
address check. Private, loopback, link-local and otherwise non-global addresses
are refused. No cookies, credentials, proxies from the environment or secrets are
used, and responses are capped. All tests use an in-memory transport.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

import httpx

from .config import settings
from .urls import InvalidURLError, normalize_url


class FetchError(Exception):
    """A fetch failed with a machine-readable ``reason``."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class UnsafeURLError(FetchError):
    pass


@dataclass
class FetchResult:
    status_code: int
    final_url: str
    text: str
    headers: dict[str, str] = field(default_factory=dict)
    redirected: bool = False
    truncated: bool = False
    retry_after: int | None = None


# Python's `is_private` does not cover every non-global range. Be explicit.
_NON_GLOBAL_V4 = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "224.0.0.0/4",
        "240.0.0.0/4",
    )
)


def is_safe_ip(value: str) -> bool:
    """True only for globally routable unicast addresses, IPv4 or IPv6."""
    try:
        address = ipaddress.ip_address(value.strip().split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if isinstance(address, ipaddress.IPv4Address):
        return not any(address in network for network in _NON_GLOBAL_V4)
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def _guard_addresses(host: str, addresses: list[str]) -> list[str]:
    if not addresses:
        raise FetchError("dns_no_addresses")
    if any(not is_safe_ip(address) for address in addresses):
        raise UnsafeURLError("ssrf_blocked")
    return sorted(set(addresses))


async def _lookup(host: str) -> list[str]:
    """Resolve A and AAAA records. Tests replace this; production uses the OS."""
    if is_safe_ip(host) or _looks_like_ip(host):
        return [host]
    try:
        answers = await asyncio.to_thread(socket.getaddrinfo, host, None)
    except (socket.gaierror, OSError) as exc:
        raise FetchError("dns_failed") from exc
    return [answer[4][0] for answer in answers if answer[4]]


def _looks_like_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


async def resolve_host(host: str) -> list[str]:
    """Resolve and validate every address before a connection is attempted."""
    return _guard_addresses(host, await _lookup(host))


async def assert_safe_url(url: str, *, allowed_host: str | None = None) -> str:
    """Return a normalised URL after scheme/host/DNS validation."""
    try:
        normalised = normalize_url(url)
    except InvalidURLError as exc:
        raise UnsafeURLError(exc.reason) from exc
    split = urlsplit(normalised)
    host = (split.hostname or "").lower()
    if not host:
        raise UnsafeURLError("host_missing")
    if allowed_host and host != allowed_host:
        raise UnsafeURLError("host_not_allowed")
    await resolve_host(host)
    return normalised


def new_client() -> httpx.AsyncClient:
    """Build a fresh, unauthenticated client with no ambient cookies or proxies."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(settings.timeout_seconds),
        follow_redirects=False,
        headers={"User-Agent": settings.user_agent},
        trust_env=False,
    )


_domain_last: dict[str, float] = {}


async def _domain_delay(host: str) -> None:
    """At most one request per second to a given host."""
    delay = settings.domain_delay_seconds
    if delay <= 0:
        return
    now = time.monotonic()
    wait = delay - (now - _domain_last.get(host, 0.0))
    if wait > 0:
        await asyncio.sleep(wait)
    _domain_last[host] = time.monotonic()


def _retry_after(headers: httpx.Headers) -> int | None:
    raw = headers.get("retry-after")
    if raw is None:
        return None
    text = raw.strip()
    if text.isdigit():
        return min(int(text), 3600)
    try:
        when = parsedate_to_datetime(text)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0, min(int((when - datetime.now(timezone.utc)).total_seconds()), 3600))
    except (TypeError, ValueError, OverflowError):
        return None


async def fetch(
    url: str,
    *,
    allowed_host: str | None = None,
    max_bytes: int | None = None,
    timeout: float | None = None,
    max_redirects: int | None = None,
) -> FetchResult:
    """GET one URL, following at most three revalidated redirects."""
    current = await assert_safe_url(url, allowed_host=allowed_host)
    cap = max_bytes if max_bytes is not None else settings.max_response_bytes
    hops = 0
    limit = max_redirects if max_redirects is not None else settings.max_redirects
    client = new_client()
    try:
        while True:
            host = (urlsplit(current).hostname or "").lower()
            await _domain_delay(host)
            request_timeout = httpx.Timeout(timeout) if timeout is not None else None
            try:
                async with client.stream("GET", current, timeout=request_timeout) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            return FetchResult(
                                response.status_code,
                                str(response.url),
                                "",
                                dict(response.headers),
                                redirected=hops > 0,
                            )
                        hops += 1
                        if hops > limit:
                            raise FetchError("too_many_redirects")
                        target = urljoin(str(response.url), location)
                        current = await assert_safe_url(
                            target, allowed_host=allowed_host
                        )
                        continue
                    if response.status_code == 429:
                        return FetchResult(
                            429,
                            str(response.url),
                            "",
                            dict(response.headers),
                            redirected=hops > 0,
                            retry_after=_retry_after(response.headers),
                        )
                    buffer = bytearray()
                    truncated = False
                    async for chunk in response.aiter_bytes(65_536):
                        remaining = cap - len(buffer)
                        if remaining <= 0:
                            truncated = True
                            break
                        if len(chunk) > remaining:
                            buffer.extend(chunk[:remaining])
                            truncated = True
                            break
                        buffer.extend(chunk)
                    encoding = response.encoding or "utf-8"
                    return FetchResult(
                        response.status_code,
                        str(response.url),
                        bytes(buffer).decode(encoding, errors="replace"),
                        dict(response.headers),
                        redirected=hops > 0,
                        truncated=truncated,
                    )
            except httpx.TimeoutException as exc:
                raise FetchError("timeout") from exc
            except httpx.RequestError as exc:
                raise FetchError("fetch_failed") from exc
    finally:
        await client.aclose()
