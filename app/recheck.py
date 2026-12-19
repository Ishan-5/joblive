"""Stateless re-check hints. Pure, deterministic, no storage."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import timeutil
from .models import ListingResult

HOUR = 3600
DAY = 24 * HOUR
# A live result must never be scheduled at 0 seconds, even if its own deadline
# is inconsistent with the verdict (e.g. a stale validThrough).
MIN_LIVE_SECONDS = 60


@dataclass(frozen=True)
class RecheckHint:
    after_seconds: int | None
    reason: str


def _seconds_until(iso: str, now: datetime, *, offset: int = HOUR) -> int | None:
    """Seconds from now until a timestamp + offset; clamped to [60, DAY]."""
    target = timeutil.parse_datetime(iso)
    if target is None:
        return None
    seconds = int(((target + timedelta(seconds=offset)) - now).total_seconds())
    return min(max(seconds, MIN_LIVE_SECONDS), DAY)


def recheck_hint(result: ListingResult, now: datetime | None = None) -> RecheckHint:
    """Return a stateless hint for when to re-check this URL.

    Rules (from the plan): ATS 404 closed -> never (archive); page dead -> 7 days;
    live with valid_through -> min(valid_through + 1h, 24h); likely_live -> 6h;
    unknown: 429 -> Retry-After (min 60s), 5xx -> 1h, robots/captcha/login/js -> 24h.
    """
    now = now or datetime.now(timezone.utc)
    status = result.status
    reason = result.evidence.reason
    method = result.method

    if status == "closed" and method.startswith("ats."):
        return RecheckHint(None, "archived_closed_ats")
    if status == "dead":
        return RecheckHint(7 * DAY, "dead_recheck_7d")
    if status == "live" and result.evidence.valid_through:
        seconds = _seconds_until(result.evidence.valid_through, now)
        if seconds is not None:
            return RecheckHint(seconds, "valid_through_plus_1h")
    if status == "live":
        return RecheckHint(DAY, "live_recheck_24h")
    if status == "likely_live":
        return RecheckHint(6 * HOUR, "likely_live_recheck_6h")
    if status == "redirected_generic":
        return RecheckHint(DAY, "redirected_recheck_24h")
    if status == "closed":
        return RecheckHint(7 * DAY, "closed_recheck_7d")

    # unknown
    if reason.startswith("rate_limited:"):
        try:
            after = int(reason.rsplit(":", 1)[1])
        except ValueError:
            after = 0
        return RecheckHint(max(60, after), "retry_after")
    if reason.startswith("http_5xx") or reason in {
        "timeout",
        "ssrf_blocked",
        "network_error",
        "response_too_large",
        "time_budget_exceeded",
    }:
        return RecheckHint(HOUR, "transient_unknown_1h")
    if reason in {
        "robots_disallowed",
        "captcha",
        "login_redirect",
        "login_wall",
        "javascript_required",
        "near_empty_body",
    } or reason.startswith("http_401") or reason.startswith("http_403"):
        return RecheckHint(DAY, "blocked_unknown_24h")
    return RecheckHint(DAY, "unknown_recheck_24h")
