"""The deterministic batch tool shared by REST, MCP and the audit script."""
from __future__ import annotations

import asyncio

from . import ats, page
from .config import settings
from .models import CheckMeta, CheckResponse, ListingResult
from .results import make_result
from .urls import InvalidURLError, normalize_url


class TooManyURLs(ValueError):
    def __init__(self) -> None:
        self.reason = "too_many_urls"
        super().__init__(f"At most {settings.max_urls} URLs per call.")


async def _check_one(raw: str) -> ListingResult:
    """Validate and check one URL. Errors are data for that URL, never a batch failure."""
    try:
        url = normalize_url(raw)
    except InvalidURLError as exc:
        shown = raw if isinstance(raw, str) else str(raw)
        return make_result(shown, "unknown", "low", "validate", f"invalid_url:{exc.reason}")

    try:
        reference = ats.parse_ats(url)
        if reference is not None:
            return await ats.check_ats(reference)
        return await page.check_page(url)
    except Exception as exc:  # one hostile URL must not fail the other 24
        return make_result(
            url,
            "unknown",
            "low",
            "check",
            f"check_error:{type(exc).__name__}",
        )


async def check_job_listings(urls: list[str]) -> CheckResponse:
    """Check up to 25 job URLs with bounded concurrency and per-URL isolation."""
    if len(urls) > settings.max_urls:
        raise TooManyURLs()

    semaphore = asyncio.Semaphore(settings.concurrency)

    async def bounded(raw: str) -> ListingResult:
        async with semaphore:
            return await _check_one(raw)

    results = await asyncio.gather(*(bounded(url) for url in urls))
    return CheckResponse(
        results=list(results),
        meta=CheckMeta(requested=len(results)),
    )
