"""REST surface: auth, limits, errors, OpenAPI and discovery."""
from __future__ import annotations

from collections import defaultdict, deque
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient

import mcp_server
from app import config, main
from app.models import CheckMeta, CheckResponse
from app.results import make_result


def canned(urls):
    return CheckResponse(
        results=[
            make_result(url, "likely_live", "medium", "fake", "fake_reason")
            for url in urls
        ],
        meta=CheckMeta(requested=len(urls)),
    )


@pytest.fixture
def client(monkeypatch):
    # The SDK session manager can only be started once per process. These REST
    # tests do not use /mcp; the single MCP transport test starts it for real.
    @asynccontextmanager
    async def noop_session_manager():
        yield

    monkeypatch.setattr(
        mcp_server.mcp.session_manager, "run", lambda: noop_session_manager()
    )
    monkeypatch.setattr(config.settings, "api_key", "")
    monkeypatch.setattr(config.settings, "trust_proxy", False)
    monkeypatch.setattr(config.settings, "rate_limit_per_min", 100)
    monkeypatch.setattr(config.settings, "rate_limit_per_day", 1000)
    monkeypatch.setattr(main, "_hits", defaultdict(deque))
    monkeypatch.setattr(main, "_day_hits", {})

    async def fake_check(urls, max_seconds=20):
        return canned(urls)

    monkeypatch.setattr(main, "check_job_listings", fake_check)
    with TestClient(main.app) as test_client:
        yield test_client


def test_health_is_open_and_says_what_the_service_is(client):
    response = client.get("/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["deterministic"] is True
    assert body["llm_used"] is False
    assert body["max_urls"] == 25
    assert body["untrusted_text"] is True


def test_check_listings_returns_the_full_response(client):
    response = client.post(
        "/v1/check-listings",
        json={"urls": ["https://example.com/jobs/1"]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["summary"]["likely_live"] == 1
    assert body["cache_ttl_hint_seconds"] == 21600
    assert body["results"][0]["untrusted_text"] is True
    assert body["results"][0]["evidence"]["reason"] == "fake_reason"


def test_max_seconds_is_validated_and_passed_to_the_service(client, monkeypatch):
    from pydantic import ValidationError

    from app.models import CheckRequest

    assert CheckRequest(urls=["https://example.com/jobs/1"]).max_seconds == 20
    assert CheckRequest(
        urls=["https://example.com/jobs/1"], max_seconds=60
    ).max_seconds == 60
    with pytest.raises(ValidationError):
        CheckRequest(urls=["https://example.com/jobs/1"], max_seconds=61)

    seen = {}

    async def recording_check(urls, max_seconds=20):
        seen["urls"] = urls
        seen["max_seconds"] = max_seconds
        return canned(urls)

    monkeypatch.setattr(main, "check_job_listings", recording_check)
    response = client.post(
        "/v1/check-listings",
        json={"urls": ["https://example.com/jobs/1"], "max_seconds": 7},
    )
    assert response.status_code == 200
    assert seen["max_seconds"] == 7
    assert "max_seconds" in client.get("/openapi.json").json()["components"]["schemas"]["CheckRequest"]["properties"]


def test_batch_cap_returns_machine_readable_error(client):
    response = client.post(
        "/v1/check-listings",
        json={"urls": ["https://example.com/jobs/1"] * 26},
    )
    assert response.status_code == 400
    assert response.json()["code"] == "too_many_urls"


def test_invalid_json_returns_machine_readable_error(client):
    response = client.post(
        "/v1/check-listings",
        content="{not json",
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"


def test_optional_bearer_key_applies_to_rest_but_not_health(client, monkeypatch):
    monkeypatch.setattr(config.settings, "api_key", "local-test-key")
    payload = {"urls": ["https://example.com/jobs/1"]}

    missing = client.post("/v1/check-listings", json=payload)
    assert missing.status_code == 401
    assert missing.json()["code"] == "unauthorized"
    assert missing.headers["www-authenticate"] == "Bearer"

    wrong = client.post(
        "/v1/check-listings",
        json=payload,
        headers={"Authorization": "Bearer wrong-key"},
    )
    assert wrong.status_code == 401

    good = client.post(
        "/v1/check-listings",
        json=payload,
        headers={"Authorization": "Bearer local-test-key"},
    )
    assert good.status_code == 200
    via_header = client.post(
        "/v1/check-listings",
        json=payload,
        headers={"X-API-Key": "local-test-key"},
    )
    assert via_header.status_code == 200
    assert client.get("/v1/health").status_code == 200


@pytest.mark.parametrize("trust_proxy", [False, True])
def test_trust_proxy_changes_the_ip_bucket(client, monkeypatch, trust_proxy):
    monkeypatch.setattr(config.settings, "rate_limit_per_min", 1)
    monkeypatch.setattr(config.settings, "trust_proxy", trust_proxy)
    monkeypatch.setattr(main, "_hits", defaultdict(deque))
    payload = {"urls": ["https://example.com/jobs/1"]}
    first = client.post(
        "/v1/check-listings",
        json=payload,
        headers={"X-Forwarded-For": "198.51.100.7"},
    )
    second = client.post(
        "/v1/check-listings",
        json=payload,
        headers={"X-Forwarded-For": "198.51.100.8"},
    )
    assert first.status_code == 200
    if trust_proxy:
        assert second.status_code == 200
    else:
        assert second.status_code == 429
        assert second.json()["code"] == "rate_limited"
        assert "retry-after" in second.headers


def test_rate_limit_is_also_per_key(client, monkeypatch):
    monkeypatch.setattr(config.settings, "api_key", "local-test-key")
    monkeypatch.setattr(config.settings, "trust_proxy", True)
    monkeypatch.setattr(config.settings, "rate_limit_per_min", 1)
    monkeypatch.setattr(main, "_hits", defaultdict(deque))
    payload = {"urls": ["https://example.com/jobs/1"]}
    headers = {"Authorization": "Bearer local-test-key"}
    assert client.post(
        "/v1/check-listings", json=payload, headers={**headers, "X-Forwarded-For": "198.51.100.1"}
    ).status_code == 200
    limited = client.post(
        "/v1/check-listings", json=payload, headers={**headers, "X-Forwarded-For": "198.51.100.2"}
    )
    assert limited.status_code == 429
    assert limited.json()["retryable"] is True


def test_openapi_and_discovery(client):
    schema = client.get("/openapi.json").json()
    assert "/v1/check-listings" in schema["paths"]
    assert "/v1/health" in schema["paths"]
    llms = client.get("/llms.txt")
    assert llms.status_code == 200
    assert "check_job_listings" in llms.text
    card = client.get("/.well-known/mcp/server-card.json").json()
    assert card["serverInfo"]["name"] == "joblive"
    assert card["transport"]["url"] == "/mcp"
    assert card["tools"][0]["name"] == "check_job_listings"


def test_mcp_is_mounted_in_the_same_app(client):
    paths = [getattr(route, "path", "") for route in main.app.routes]
    assert "/mcp" in paths
