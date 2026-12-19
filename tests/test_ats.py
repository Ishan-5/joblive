"""ATS API tests: exact-URL parsing, allowlisted hosts and deterministic verdicts."""
from __future__ import annotations

import pytest

from app import ats
from app.models import ListingResult


def test_parse_ats_accepts_only_exact_known_url_shapes():
    cases = {
        "https://boards.greenhouse.io/acme/jobs/123": (
            "greenhouse",
            "acme",
            "123",
            "https://boards-api.greenhouse.io/v1/boards/acme/jobs/123",
        ),
        "https://job-boards.greenhouse.io/acme/jobs/123": (
            "greenhouse",
            "acme",
            "123",
            "https://boards-api.greenhouse.io/v1/boards/acme/jobs/123",
        ),
        "https://jobs.lever.co/acme/987": (
            "lever",
            "acme",
            "987",
            "https://api.lever.co/v0/postings/acme/987",
        ),
        "https://jobs.lever.co/acme/987/apply": (
            "lever",
            "acme",
            "987",
            "https://api.lever.co/v0/postings/acme/987",
        ),
        "https://jobs.eu.lever.co/acme/987/apply": (
            "lever_eu",
            "acme",
            "987",
            "https://api.eu.lever.co/v0/postings/acme/987",
        ),
        "https://jobs.eu.lever.co/acme/987": (
            "lever_eu",
            "acme",
            "987",
            "https://api.eu.lever.co/v0/postings/acme/987",
        ),
        "https://jobs.ashbyhq.com/acme/abc-123": (
            "ashby",
            "acme",
            "abc-123",
            "https://api.ashbyhq.com/posting-api/job-board/acme",
        ),
        "https://jobs.ashbyhq.com/acme/abc-123/application": (
            "ashby",
            "acme",
            "abc-123",
            "https://api.ashbyhq.com/posting-api/job-board/acme",
        ),
    }
    for url, expected in cases.items():
        ref = ats.parse_ats(url)
        assert ref is not None
        assert (ref.kind, ref.board, ref.id, ref.api_url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/jobs/123",
        "https://boards.greenhouse.io/acme",
        "https://boards.greenhouse.io/acme/jobs/123/extra",
        "https://boards.greenhouse.io.evil.test/acme/jobs/123",
        "https://jobs.lever.co/acme/jobs/123",
        "https://jobs.ashbyhq.com/acme/abc/apply",
        "https://jobs.eu.lever.co.evil.test/acme/1",
    ],
)
def test_parse_ats_never_guesses_a_board_from_a_domain(url):
    assert ats.parse_ats(url) is None


@pytest.mark.asyncio
async def test_greenhouse_200_is_live_from_api_only(mock_http):
    mock_http.add(
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs/123",
        json={"id": 123, "title": "Platform Engineer"},
    )
    ref = ats.parse_ats("https://boards.greenhouse.io/acme/jobs/123")
    result = await ats.check_ats(ref)
    assert isinstance(result, ListingResult)
    assert result.status == "live"
    assert result.confidence == "high"
    assert result.method == "ats.greenhouse"
    assert result.evidence.http_status == 200
    assert result.evidence.matched_phrase == ""
    assert result.evidence.reason == "greenhouse_api_200"
    assert result.source_domain == "boards.greenhouse.io"
    assert result.checked_at == "2026-12-19T12:00:00Z"
    assert result.untrusted_text is True
    assert mock_http.hosts() == ["boards-api.greenhouse.io"]


@pytest.mark.asyncio
async def test_greenhouse_404_is_closed(mock_http):
    mock_http.add(
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs/123", status=404
    )
    result = await ats.check_ats(
        ats.parse_ats("https://job-boards.greenhouse.io/acme/jobs/123")
    )
    assert result.status == "closed"
    assert result.confidence == "high"
    assert result.evidence.reason == "ats_404"
    assert result.method == "ats.greenhouse"


@pytest.mark.asyncio
async def test_lever_200_is_live(mock_http):
    mock_http.add(
        "https://api.lever.co/v0/postings/acme/987",
        json={"text": "Data Engineer", "id": "987"},
    )
    result = await ats.check_ats(ats.parse_ats("https://jobs.lever.co/acme/987"))
    assert result.status == "live"
    assert result.method == "ats.lever"
    assert result.evidence.matched_phrase == ""
    assert mock_http.hosts() == ["api.lever.co"]


@pytest.mark.asyncio
async def test_lever_eu_uses_eu_api_and_404_is_closed(mock_http):
    mock_http.add("https://api.eu.lever.co/v0/postings/acme/987", status=404)
    result = await ats.check_ats(ats.parse_ats("https://jobs.eu.lever.co/acme/987"))
    assert result.status == "closed"
    assert result.method == "ats.lever_eu"
    assert result.evidence.reason == "ats_404"
    assert mock_http.hosts() == ["api.eu.lever.co"]


@pytest.mark.asyncio
async def test_ashby_id_present_is_live(mock_http):
    mock_http.add(
        "https://api.ashbyhq.com/posting-api/job-board/acme",
        json={"jobs": [{"id": "abc-123", "title": "Designer"}, {"id": "other"}]},
    )
    result = await ats.check_ats(
        ats.parse_ats("https://jobs.ashbyhq.com/acme/abc-123")
    )
    assert result.status == "live"
    assert result.method == "ats.ashby"
    assert result.evidence.reason == "ashby_id_present"
    assert result.evidence.matched_phrase == ""


@pytest.mark.asyncio
async def test_ashby_id_absent_is_closed(mock_http):
    mock_http.add(
        "https://api.ashbyhq.com/posting-api/job-board/acme",
        json={"jobs": [{"id": "other", "title": "Designer"}]},
    )
    result = await ats.check_ats(
        ats.parse_ats("https://jobs.ashbyhq.com/acme/abc-123")
    )
    assert result.status == "closed"
    assert result.confidence == "high"
    assert result.evidence.reason == "ashby_id_absent"


@pytest.mark.asyncio
async def test_ashby_board_404_is_unknown_not_closed(mock_http):
    mock_http.add("https://api.ashbyhq.com/posting-api/job-board/acme", status=404)
    result = await ats.check_ats(
        ats.parse_ats("https://jobs.ashbyhq.com/acme/abc-123")
    )
    assert result.status == "unknown"
    assert result.confidence == "low"
    assert result.evidence.reason == "ashby_board_not_found"


@pytest.mark.asyncio
async def test_ashby_malformed_json_is_unknown(mock_http):
    mock_http.add(
        "https://api.ashbyhq.com/posting-api/job-board/acme", text="not json"
    )
    result = await ats.check_ats(
        ats.parse_ats("https://jobs.ashbyhq.com/acme/abc-123")
    )
    assert result.status == "unknown"
    assert result.evidence.reason == "ats_invalid_json"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500, 503])
async def test_rate_limits_and_server_errors_are_unknown(mock_http, status):
    url = "https://boards-api.greenhouse.io/v1/boards/acme/jobs/123"
    mock_http.add(
        url,
        status=status,
        headers={"retry-after": "17"} if status == 429 else {},
        text="error",
    )
    result = await ats.check_ats(ats.parse_ats("https://boards.greenhouse.io/acme/jobs/123"))
    assert result.status == "unknown"
    assert result.confidence == "low"
    if status == 429:
        assert result.evidence.reason == "rate_limited:17"
    else:
        assert result.evidence.reason == f"ats_5xx:{status}"
    assert result.evidence.http_status == status
