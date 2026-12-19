"""Smoke-check a running joblive deployment (REST + MCP discovery).

    python scripts/smoke.py                         # http://127.0.0.1:8000
    python scripts/smoke.py https://joblive.onrender.com --api-key <key>

The check posts a deliberately invalid URL (``ftp://...``) so no outbound job
fetch happens: it verifies the full response schema and per-URL isolation without
touching the network. Set ``JOBLIVE_API_KEY`` in the environment to send the
optional bearer key when the deployment requires it.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def run_smoke(client: Any = None, *, api_key: str = "", base_url: str = "http://127.0.0.1:8000") -> bool:
    """Run four read-only probes. Returns True only when all of them pass."""
    own_client = False
    if client is None:
        import httpx

        client = httpx.Client(base_url=base_url, timeout=10.0, trust_env=False)
        own_client = True

    headers = _headers(api_key)
    checks: list[tuple[str, bool, str]] = []
    try:
        response = client.get("/v1/health", headers=headers)
        body = response.json() if response.status_code == 200 else {}
        ok = (
            response.status_code == 200
            and body.get("status") == "ok"
            and body.get("deterministic") is True
            and body.get("llm_used") is False
            and body.get("max_urls") == 25
        )
        checks.append(("health", ok, f"HTTP {response.status_code}"))

        response = client.get("/.well-known/mcp/server-card.json", headers=headers)
        tools = response.json().get("tools", []) if response.status_code == 200 else []
        ok = response.status_code == 200 and any(
            tool.get("name") == "check_job_listings" for tool in tools
        )
        checks.append(("server-card", ok, f"HTTP {response.status_code}"))

        response = client.get("/llms.txt", headers=headers)
        ok = response.status_code == 200 and "check_job_listings" in response.text
        checks.append(("llms.txt", ok, f"HTTP {response.status_code}"))

        # Invalid scheme: guaranteed no fetch, yet the full schema is exercised.
        response = client.post(
            "/v1/check-listings",
            json={"urls": ["ftp://example.com/job"]},
            headers={**headers, "Content-Type": "application/json"},
        )
        body = response.json() if response.status_code == 200 else {}
        results = body.get("results", [])
        ok = (
            response.status_code == 200
            and len(results) == 1
            and results[0].get("status") == "unknown"
            and results[0].get("untrusted_text") is True
            and results[0].get("evidence", {}).get("reason", "").startswith("invalid_url:")
            and body.get("summary", {}).get("unknown") == 1
            and "cache_ttl_hint_seconds" in body
        )
        checks.append(("check-listings", ok, f"HTTP {response.status_code}"))
    finally:
        if own_client:
            client.close()

    for name, ok, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    passed = sum(1 for _, ok, _ in checks if ok)
    print(f"Smoke: {passed}/{len(checks)} checks passed")
    return all(ok for _, ok, _ in checks)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url", nargs="?", default="http://127.0.0.1:8000")
    parser.add_argument("--api-key", default=os.getenv("JOBLIVE_API_KEY", ""))
    args = parser.parse_args(argv)
    return 0 if run_smoke(base_url=args.base_url, api_key=args.api_key) else 1


if __name__ == "__main__":
    raise SystemExit(main())
