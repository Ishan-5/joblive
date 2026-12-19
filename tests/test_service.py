"""Batch orchestration: caps, isolation, pacing and response invariants."""
from __future__ import annotations

import asyncio

import pytest

from app import page, service
from app.models import CheckResponse, STATUSES


@pytest.mark.asyncio
async def test_response_schema_summary_and_checked_at(mock_http):
    mock_http.add(
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs/1",
        json={"id": 1, "title": "Engineer"},
    )
    mock_http.add(
        "https://example.com/jobs/2",
        text="<p>Apply now. Responsibilities and qualifications. Remote.</p>",
    )
    mock_http.add("https://example.com/jobs/3", status=404, text="gone")
    mock_http.add("https://api.ashbyhq.com/posting-api/job-board/acme", status=404)

    response = await service.check_job_listings(
        [
            "https://boards.greenhouse.io/acme/jobs/1",
            "https://example.com/jobs/2",
            "https://example.com/jobs/3",
            "https://jobs.ashbyhq.com/acme/missing",
        ]
    )
    assert isinstance(response, CheckResponse)
    assert response.summary == {
        "live": 1,
        "likely_live": 1,
        "closed": 0,
        "dead": 1,
        "redirected_generic": 0,
        "unknown": 1,
    }
    assert sum(response.summary.values()) == 4 == response.meta.requested
    assert sorted(response.summary) == sorted(STATUSES)
    assert response.cache_ttl_hint_seconds == 21600
    assert response.meta.llm_used is False
    assert all(item.checked_at == "2026-12-19T12:00:00Z" for item in response.results)
    assert all(item.untrusted_text is True for item in response.results)


@pytest.mark.asyncio
async def test_batch_size_is_capped_at_25(monkeypatch):
    async def fake_page(url):
        from app.results import make_result

        return make_result(url, "unknown", "low", "fake", "fake_reason")

    monkeypatch.setattr(page, "check_page", fake_page)
    with pytest.raises(service.TooManyURLs) as exc:
        await service.check_job_listings(["https://example.com/jobs/1"] * 26)
    assert exc.value.reason == "too_many_urls"
    response = await service.check_job_listings(["https://example.com/jobs/1"] * 25)
    assert len(response.results) == 25


@pytest.mark.asyncio
async def test_invalid_and_failing_urls_never_fail_the_batch(monkeypatch, mock_http):
    async def fake_page(url):
        if url.endswith("/boom"):
            raise RuntimeError("page exploded")
        from app.results import make_result

        return make_result(url, "likely_live", "medium", "fake", "fake_reason")

    monkeypatch.setattr(page, "check_page", fake_page)
    response = await service.check_job_listings(
        ["ftp://example.com/jobs/1", "https://example.com/boom", "https://example.com/ok"]
    )
    reasons = [item.evidence.reason for item in response.results]
    assert reasons[0] == "invalid_url:scheme_not_allowed"
    assert reasons[1] == "check_error:RuntimeError"
    assert response.results[2].status == "likely_live"
    assert "page exploded" not in str(response.model_dump())


@pytest.mark.asyncio
async def test_at_most_three_concurrent_fetches(monkeypatch):
    active = 0
    peak = 0

    async def fake_page(url):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        from app.results import make_result

        return make_result(url, "likely_live", "medium", "fake", "fake_reason")

    monkeypatch.setattr(page, "check_page", fake_page)
    await service.check_job_listings(
        [f"https://example.com/jobs/{i}" for i in range(12)]
    )
    assert peak <= 3


@pytest.mark.asyncio
async def test_time_budget_marks_unchecked_urls_unknown(monkeypatch):
    from app.results import make_result

    async def slow_page(url):
        await asyncio.sleep(0.05)
        return make_result(url, "live", "high", "fake", "fake_reason")

    monkeypatch.setattr(page, "check_page", slow_page)
    urls = [f"https://example.com/jobs/{i}" for i in range(6)]
    response = await service.check_job_listings(urls, max_seconds=0.01)
    assert [item.status for item in response.results] == ["unknown"] * 6
    assert all(
        item.evidence.reason == "time_budget_exceeded" for item in response.results
    )
    assert all(item.checked_at for item in response.results)
    assert [item.url for item in response.results] == urls


@pytest.mark.asyncio
async def test_time_budget_allows_work_within_the_budget(monkeypatch):
    from app.results import make_result

    async def quick_page(url):
        await asyncio.sleep(0)
        return make_result(url, "live", "high", "fake", "fake_reason")

    monkeypatch.setattr(page, "check_page", quick_page)
    response = await service.check_job_listings(
        ["https://example.com/jobs/1"], max_seconds=1
    )
    assert response.results[0].status == "live"


@pytest.mark.asyncio
async def test_normalisation_applies_before_a_check(monkeypatch):
    seen = []

    async def fake_page(url):
        seen.append(url)
        from app.results import make_result

        return make_result(url, "unknown", "low", "fake", "fake_reason")

    monkeypatch.setattr(page, "check_page", fake_page)
    await service.check_job_listings([" HTTPS://Example.COM:443#fragment "])
    assert seen == ["https://example.com/"]
