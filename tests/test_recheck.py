"""Re-check hints are stateless and deterministic."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.models import JobEvidence, ListingResult
from app.recheck import recheck_hint


def result(status, reason, *, method="page.http_text", valid_through=None):
    return ListingResult(
        url="https://example.com/jobs/1",
        status=status,
        confidence="low",
        method=method,
        evidence=JobEvidence(reason=reason, valid_through=valid_through),
        source_domain="example.com",
        checked_at="2026-12-19T12:00:00Z",
    )


NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)


def test_ats_closed_is_archived():
    hint = recheck_hint(result("closed", "ats_404", method="ats.greenhouse"), NOW)
    assert (hint.after_seconds, hint.reason) == (None, "archived_closed_ats")


def test_dead_rechecks_in_7_days():
    hint = recheck_hint(result("dead", "http_404"), NOW)
    assert hint.after_seconds == 7 * 24 * 3600
    assert hint.reason == "dead_recheck_7d"


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _live_hint(valid_through: str):
    return recheck_hint(
        result("live", "jsonld_jobposting_valid", valid_through=valid_through), NOW
    )


def test_live_valid_through_two_hours_out_is_7200_plus_1h():
    hint = _live_hint(_iso(NOW + timedelta(hours=2)))
    assert (hint.after_seconds, hint.reason) == (7200 + 3600, "valid_through_plus_1h")


def test_live_valid_through_tomorrow_is_capped_at_24h():
    hint = _live_hint(_iso(NOW + timedelta(days=1)))
    assert (hint.after_seconds, hint.reason) == (86400, "valid_through_plus_1h")


def test_live_valid_through_ten_days_out_is_capped_at_24h():
    hint = _live_hint(_iso(NOW + timedelta(days=10)))
    assert (hint.after_seconds, hint.reason) == (86400, "valid_through_plus_1h")


def test_live_valid_through_already_past_never_returns_zero():
    hint = _live_hint(_iso(NOW - timedelta(hours=1)))
    assert 0 < hint.after_seconds <= 86400
    assert hint.reason == "valid_through_plus_1h"


def test_live_date_only_valid_through_same_day_never_returns_zero():
    # The old midnight parse returned 0 here; a date means end of that day.
    hint = _live_hint("2026-12-19")
    assert 0 < hint.after_seconds <= 86400
    assert hint.reason == "valid_through_plus_1h"


def test_live_without_valid_through_is_24h():
    hint = recheck_hint(result("live", "jsonld_jobposting_valid"), NOW)
    assert (hint.after_seconds, hint.reason) == (86400, "live_recheck_24h")


def test_likely_live_is_6h():
    hint = recheck_hint(result("likely_live", "job_like_content"), NOW)
    assert (hint.after_seconds, hint.reason) == (21600, "likely_live_recheck_6h")


def test_unknown_429_uses_retry_after_min_60():
    hint = recheck_hint(result("unknown", "rate_limited:9"), NOW)
    assert (hint.after_seconds, hint.reason) == (60, "retry_after")
    hint = recheck_hint(result("unknown", "rate_limited:120"), NOW)
    assert hint.after_seconds == 120


def test_unknown_5xx_is_1h():
    hint = recheck_hint(result("unknown", "http_5xx:503"), NOW)
    assert (hint.after_seconds, hint.reason) == (3600, "transient_unknown_1h")


def test_blocked_unknowns_are_24h():
    for reason in (
        "robots_disallowed",
        "captcha",
        "login_redirect",
        "login_wall",
        "javascript_required",
        "near_empty_body",
        "http_401",
        "http_403",
    ):
        hint = recheck_hint(result("unknown", reason), NOW)
        assert (hint.after_seconds, hint.reason) == (86400, "blocked_unknown_24h"), reason


def test_time_budget_exceeded_is_transient():
    hint = recheck_hint(result("unknown", "time_budget_exceeded"), NOW)
    assert hint.after_seconds == 3600
