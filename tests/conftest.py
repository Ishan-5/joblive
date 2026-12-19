"""Shared, fully offline test fixtures. No test in this suite uses real HTTP."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

import httpx
import pytest

from app import config, net, robots, timeutil

PUBLIC_IP = "93.184.216.34"


class MockRouter:
    """An in-memory HTTP router. Registered URLs are the only ones that exist."""

    def __init__(self) -> None:
        self.responses: dict[tuple[str, str], Any] = {}
        self.dns: dict[str, list[str]] = {}
        self.calls: list[httpx.Request] = []
        self.lookups: list[str] = []
        self.default: httpx.Response | Exception = httpx.Response(
            404, text="not found", request=httpx.Request("GET", "https://invalid")
        )

    def add(
        self,
        url: str,
        *,
        status: int = 200,
        text: str = "",
        json: Any = None,
        headers: dict[str, str] | None = None,
        error: Exception | None = None,
    ) -> None:
        body = {"json": json} if json is not None else {"text": text}
        self.responses[("GET", url)] = error or httpx.Response(
            status,
            headers=headers or {},
            request=httpx.Request("GET", url),
            **body,
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        value = self.responses.get((request.method, str(request.url)), self.default)
        if isinstance(value, Exception):
            raise value
        return httpx.Response(
            value.status_code,
            content=value.content,
            headers=value.headers,
            request=request,
        )

    def hosts(self) -> list[str]:
        return [request.url.host for request in self.calls]


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    monkeypatch.setattr(timeutil, "utc_now", lambda: "2026-12-19T12:00:00Z")
    return "2026-12-19T12:00:00Z"


@pytest.fixture
def mock_http(monkeypatch):
    router = MockRouter()

    async def fake_lookup(host: str) -> list[str]:
        router.lookups.append(host)
        if net._looks_like_ip(host.strip("[]")):
            # Mirror production: an IP literal is its own DNS answer.
            return [host.strip("[]")]
        return router.dns.get(host.lower(), [PUBLIC_IP])

    def client_factory(**kwargs):
        kwargs.pop("transport", None)
        kwargs["transport"] = httpx.MockTransport(router.handler)
        kwargs["follow_redirects"] = False
        return httpx.AsyncClient(**kwargs)

    monkeypatch.setattr(net, "_lookup", fake_lookup)
    monkeypatch.setattr(net, "new_client", client_factory)
    monkeypatch.setattr(net, "_domain_last", {})
    monkeypatch.setattr(robots, "_cache", {})
    monkeypatch.setattr(config.settings, "domain_delay_seconds", 0.0)
    return router
