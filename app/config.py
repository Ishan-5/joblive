"""Runtime configuration, loaded once from environment / .env.

joblive is deterministic: there is no model key, no provider endpoint and no
generation path. External fetches are read-only and use no credentials.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _csv(name: str, default: str = "") -> list[str]:
    raw = os.getenv(name, default) or ""
    return [part.strip() for part in raw.split(",") if part.strip()]


class Settings:
    # Optional static bearer key for REST and MCP. Empty means open demo mode.
    api_key: str = (os.getenv("JOBLIVE_API_KEY") or "").strip()

    trust_proxy: bool = (os.getenv("TRUST_PROXY") or "").lower() in {"1", "true", "yes"}
    rate_limit_per_min: int = _int("RATE_LIMIT_PER_MIN", 30)
    rate_limit_per_day: int = _int("RATE_LIMIT_PER_DAY", 500)
    allowed_origins: list[str] = _csv("ALLOWED_ORIGINS")

    max_urls: int = 25
    max_url_chars: int = 2048
    max_redirects: int = 3
    max_response_bytes: int = 1_000_000
    timeout_seconds: float = _float("REQUEST_TIMEOUT_SECONDS", 10.0)
    concurrency: int = 3
    domain_delay_seconds: float = 1.0
    cache_ttl_hint_seconds: int = 21600
    robots_cache_seconds: int = 3600
    user_agent: str = "joblive/1.0 (+https://joblive.example; deterministic job-link check)"
    mcp_allowed_hosts: list[str] = _csv("MCP_ALLOWED_HOSTS")


settings = Settings()
