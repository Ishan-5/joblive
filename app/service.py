"""The deterministic batch tool shared by REST, MCP and the audit script."""
from __future__ import annotations

import asyncio

from . import ats, page
from .config import settings
from .models import CheckMeta, CheckResponse, ListingResult
from .recheck import recheck_hint
from .results import make_result
from .urls import InvalidURLError, normalize_url


class TooManyURLs(ValueError):
    def __init__(self) -> None:
        self.reason = "too_many_urls"
        super().__init__(f"At most {settings.max_urls} URLs per call.")


def _with_recheck(result: ListingResult) -> ListingResult:
    hint = recheck_hint(result)
    return result.model_copy(
        update={
            "recheck_after_seconds": hint.after_seconds,
            "recheck_reason": hint.reason,
        }
    )


async def _check_one(raw: str) -> ListingResult:
    """Validate and check one URL. Errors are data for that URL, never a batch failure."""
    try:
        url = normalize_url(raw)
    except InvalidURLError as exc:
        shown = raw if isinstance(raw, str) else str(raw)
        return _with_recheck(
            make_result(shown, "unknown", "low", "validate", f"invalid_url:{exc.reason}")
        )

    try:
        reference = ats.parse_ats(url)
        if reference is not None:
            return _with_recheck(await ats.check_ats(reference))
        return _with_recheck(await page.check_page(url))
    except Exception as exc:  # one hostile URL must not fail the other 24
        return _with_recheck(
            make_result(
                url,
                "unknown",
                "low",
                "check",
                f"check_error:{type(exc).__name__}",
            )
        )


def _budget(max_seconds: int) -> float:
    """Clamp callers that bypass the REST schema (MCP and the audit script)."""
    try:
        value = float(max_seconds)
    except (TypeError, ValueError):
        value = 20.0
    return min(60.0, max(0.0, value))


def _unbudgeted(url: str) -> ListingResult:
    shown = url if isinstance(url, str) else str(url)
    return _with_recheck(
        make_result(shown, "unknown", "low", "time_budget", "time_budget_exceeded")
    )


async def check_job_listings(
    urls: list[str], max_seconds: int = 20
) -> CheckResponse:
    """Check up to 25 job URLs with bounded concurrency and per-URL isolation.

    ``max_seconds`` is a wall-clock budget for the entire batch. A URL that has
    not been checked by the deadline is reported as ``unknown`` with reason
    ``time_budget_exceeded``; urls are never silently dropped.
    """
    if len(urls) > settings.max_urls:
        raise TooManyURLs()

    budget = _budget(max_seconds)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + budget
    semaphore = asyncio.Semaphore(settings.concurrency)

    async def bounded(raw: str) -> ListingResult:
        async with semaphore:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return _unbudgeted(raw)
            try:
                return await asyncio.wait_for(_check_one(raw), timeout=remaining)
            except asyncio.TimeoutError:
                return _unbudgeted(raw)

    results = await asyncio.gather(*(bounded(url) for url in urls))
    return CheckResponse(
        results=list(results),
        meta=CheckMeta(requested=len(results)),
    )
