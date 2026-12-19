"""One place that builds every ListingResult, so all surfaces share the schema."""
from __future__ import annotations

from . import timeutil
from .models import Confidence, JobEvidence, JobMetadata, ListingResult, Status
from .urls import source_domain


def make_result(
    url: str,
    status: Status,
    confidence: Confidence,
    method: str,
    reason: str,
    *,
    http_status: int | None = None,
    final_url: str = "",
    matched_phrase: str = "",
    valid_through: str | None = None,
    date_posted: str | None = None,
    age_days: int | None = None,
    job_metadata: JobMetadata | None = None,
    recheck_after_seconds: int | None = None,
    recheck_reason: str = "",
) -> ListingResult:
    """Build a result with a checked_at stamp and a short, verbatim phrase only."""
    try:
        domain = source_domain(url)
    except ValueError:
        domain = ""
    return ListingResult(
        url=url,
        status=status,
        confidence=confidence,
        method=method,
        evidence=JobEvidence(
            http_status=http_status,
            final_url=final_url,
            matched_phrase=matched_phrase[:200],
            valid_through=valid_through,
            date_posted=date_posted,
            age_days=age_days,
            reason=reason,
            job_metadata=job_metadata,
        ),
        source_domain=domain,
        checked_at=timeutil.utc_now(),
        recheck_after_seconds=recheck_after_seconds,
        recheck_reason=recheck_reason,
    )
