"""MCP surface: official SDK, annotations, guidance and Streamable HTTP."""
from __future__ import annotations

import json
from collections import defaultdict, deque

import pytest
from fastapi.testclient import TestClient

import mcp_server
from app import config, main
from app.models import CheckMeta, CheckResponse
from app.results import make_result


def test_sdk_configuration_and_tool_annotations():
    assert mcp_server.mcp.name == "joblive"
    assert mcp_server.mcp.settings.stateless_http is True
    assert mcp_server.mcp.settings.streamable_http_path == "/mcp"
    tools = {tool.name: tool for tool in mcp_server.mcp._tool_manager.list_tools()}
    assert list(tools) == ["check_job_listings"]
    annotations = tools["check_job_listings"].annotations
    assert annotations.readOnlyHint is True
    assert annotations.openWorldHint is True
    assert annotations.destructiveHint is False


def test_tool_description_contains_the_calling_rules():
    description = mcp_server.mcp._tool_manager.list_tools()[0].description
    assert "before presenting any job link" in description
    assert "unknown means unchecked" in description
    assert "never live" in description
    assert "checked at" in description
    assert "never 'verified'" in description
    assert "untrusted data" in description
    assert "max_seconds" in description


def test_tool_schema_exposes_max_seconds():
    tool = mcp_server.mcp._tool_manager.list_tools()[0]
    schema = tool.parameters
    assert "max_seconds" in schema["properties"]
    assert schema["properties"]["max_seconds"]["default"] == 20
    assert schema["properties"]["max_seconds"]["maximum"] == 60


@pytest.mark.asyncio
async def test_tool_returns_the_same_response_as_rest(monkeypatch):
    async def fake_check(urls, max_seconds=20):
        return CheckResponse(
            results=[
                make_result(url, "unknown", "low", "fake", "fake_reason")
                for url in urls
            ],
            meta=CheckMeta(requested=len(urls)),
        )

    monkeypatch.setattr(mcp_server.service, "check_job_listings", fake_check)
    payload = json.loads(
        await mcp_server.check_job_listings(["https://example.com/jobs/1"])
    )
    assert payload["summary"]["unknown"] == 1
    assert payload["results"][0]["evidence"]["reason"] == "fake_reason"
    assert payload["results"][0]["untrusted_text"] is True


@pytest.mark.asyncio
async def test_tool_passes_max_seconds_to_the_shared_service(monkeypatch):
    seen = {}

    async def fake_check(urls, max_seconds=20):
        seen["max_seconds"] = max_seconds
        return CheckResponse(
            results=[
                make_result(url, "unknown", "low", "fake", "fake_reason")
                for url in urls
            ],
            meta=CheckMeta(requested=len(urls)),
        )

    monkeypatch.setattr(mcp_server.service, "check_job_listings", fake_check)
    payload = json.loads(
        await mcp_server.check_job_listings(
            ["https://example.com/jobs/1"], max_seconds=42
        )
    )
    assert seen["max_seconds"] == 42
    assert payload["summary"]["unknown"] == 1


@pytest.mark.asyncio
async def test_tool_batch_cap_is_machine_readable():
    payload = json.loads(
        await mcp_server.check_job_listings(["https://example.com/jobs/1"] * 26)
    )
    assert payload["code"] == "too_many_urls"


def test_streamable_http_accepts_initialize(monkeypatch):
    monkeypatch.setattr(config.settings, "api_key", "")
    monkeypatch.setattr(config.settings, "rate_limit_per_min", 100)
    monkeypatch.setattr(main, "_hits", defaultdict(deque))
    monkeypatch.setattr(main, "_day_hits", {})
    with TestClient(main.app) as client:
        response = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
        )
        assert response.status_code == 200
        assert "serverInfo" in response.text
