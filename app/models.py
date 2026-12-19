"""Pydantic wire models shared by the REST API, the MCP tool and the audit script.

Nothing here is generated: every result is a deterministic status plus a short,
machine-readable reason and, at most, one verbatim matched phrase.
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

# Returned strings are untrusted data. Remove markup and control characters so a
# hostile page or API payload cannot inject terminal/HTML content into callers.
_MARKUP = re.compile(r"<[^>]*>")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_MAX_STRING = 200


def safe_text(value: str | None) -> str | None:
    """Strip markup and control characters, then cap at 200 characters."""
    if value is None:
        return None
    return _CONTROL.sub("", _MARKUP.sub("", str(value)))[:_MAX_STRING]

Status = Literal[
    "live",
    "likely_live",
    "closed",
    "dead",
    "redirected_generic",
    "unknown",
]
STATUSES: tuple[str, ...] = (
    "live",
    "likely_live",
    "closed",
    "dead",
    "redirected_generic",
    "unknown",
)
Confidence = Literal["high", "medium", "low"]


class JobSalary(BaseModel):
    """Only validated salary fields a caller can safely compare; never free text."""

    currency: str | None = None
    min: str | None = None
    max: str | None = None
    unit: str | None = None

    @field_validator("currency", "min", "max", "unit", mode="before")
    @classmethod
    def _safe(cls, value: object) -> str | None:
        if value is None:
            return None
        return safe_text(str(value))


class JobMetadata(BaseModel):
    """Optional JSON-LD facts from the same fetch. Never required, never guessed."""

    base_salary: JobSalary | None = None
    employment_type: str | None = None
    is_remote: bool | None = None

    @field_validator("employment_type", mode="before")
    @classmethod
    def _safe(cls, value: object) -> str | None:
        if value is None:
            return None
        return safe_text(str(value))


class JobEvidence(BaseModel):
    """Why a URL got its status. Page text appears only as a verbatim short span."""

    http_status: int | None = None
    final_url: str = ""
    matched_phrase: str = ""
    valid_through: str | None = None
    date_posted: str | None = None
    age_days: int | None = None
    reason: str
    job_metadata: JobMetadata | None = None

    @field_validator(
        "final_url", "matched_phrase", "reason", "valid_through", "date_posted",
        mode="before",
    )
    @classmethod
    def _safe_strings(cls, value: str | None) -> str | None:
        # matched_phrase is only ever a verbatim closed-text match; all other
        # strings here are short machine-readable values.
        return safe_text(value)


class ListingResult(BaseModel):
    """One URL's point-in-time verdict."""

    url: str
    status: Status
    confidence: Confidence
    method: str
    evidence: JobEvidence
    source_domain: str
    checked_at: str
    untrusted_text: bool = True
    recheck_after_seconds: int | None = None
    recheck_reason: str = ""

    @field_validator(
        "url", "method", "source_domain", "checked_at", "recheck_reason", mode="before"
    )
    @classmethod
    def _safe_strings(cls, value: str) -> str:
        return str(safe_text(value) or "")

    @model_validator(mode="after")
    def _untrusted_always(self):
        self.untrusted_text = True
        return self


class CheckMeta(BaseModel):
    requested: int = 0
    llm_used: bool = False


class CheckRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1, max_length=25)
    max_seconds: int = Field(
        default=20,
        ge=1,
        le=60,
        description="Total wall-clock budget for the whole batch, in seconds.",
    )


class CheckResponse(BaseModel):
    results: list[ListingResult] = Field(default_factory=list)
    summary: dict[Status, int] = Field(default_factory=dict)
    cache_ttl_hint_seconds: int = 21600
    meta: CheckMeta = Field(default_factory=CheckMeta)

    @model_validator(mode="after")
    def _counts(self):
        counts: dict[str, int] = {status: 0 for status in STATUSES}
        for result in self.results:
            counts[result.status] += 1
        self.summary = counts  # type: ignore[assignment]
        return self
