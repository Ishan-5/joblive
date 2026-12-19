"""Wire-model tests. The response shape is part of the public contract."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.models import (
    STATUSES,
    CheckMeta,
    CheckResponse,
    JobEvidence,
    ListingResult,
)


def test_every_status_has_a_confidence_and_is_serialisable():
    results = []
    for status in STATUSES:
        result = ListingResult(
            url="https://example.com/jobs/1",
            status=status,
            confidence="high",
            method="test",
            evidence=JobEvidence(reason="test_reason"),
            source_domain="example.com",
            checked_at="2026-12-19T12:00:00Z",
        )
        assert result.untrusted_text is True
        dumped = result.model_dump()
        assert dumped["status"] == status
        assert set(dumped["evidence"]) == {
            "http_status",
            "final_url",
            "matched_phrase",
            "valid_through",
            "date_posted",
            "age_days",
            "reason",
            "job_metadata",
        }
        results.append(result)

    response = CheckResponse(results=results, meta=CheckMeta(requested=len(results)))
    assert response.cache_ttl_hint_seconds == 21600
    assert response.meta.llm_used is False
    assert response.summary == {status: 1 for status in STATUSES}
    assert sum(response.summary.values()) == len(results)


def test_matched_phrase_is_never_longer_than_200_chars():
    evidence = JobEvidence(reason="matched", matched_phrase="x" * 500)
    assert evidence.matched_phrase == "x" * 200


def test_untrusted_text_cannot_be_turned_off_by_a_caller():
    result = ListingResult(
        url="https://example.com/jobs/1",
        status="unknown",
        confidence="low",
        method="test",
        evidence=JobEvidence(reason="test"),
        source_domain="example.com",
        checked_at="2026-12-19T12:00:00Z",
        untrusted_text=False,
    )
    assert result.untrusted_text is True


def test_unknown_status_is_rejected():
    with pytest.raises(ValidationError):
        ListingResult(
            url="https://example.com/jobs/1",
            status="verified",
            confidence="high",
            method="test",
            evidence=JobEvidence(reason="test"),
            source_domain="example.com",
            checked_at="2026-12-19T12:00:00Z",
        )


def test_check_request_caps_the_batch_size():
    from app.models import CheckRequest

    with pytest.raises(ValidationError):
        CheckRequest(urls=["https://example.com"] * 26)
    assert len(CheckRequest(urls=["https://example.com"] * 25).urls) == 25
