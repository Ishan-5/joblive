"""Pydantic wire models shared by the REST API, the MCP tool and the audit script.

Nothing here is generated: every result is a deterministic status plus a short,
machine-readable reason and, at most, one verbatim matched phrase.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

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


class JobEvidence(BaseModel):
    """Why a URL got its status. Page text appears only as a verbatim short span."""

    http_status: int | None = None
    final_url: str = ""
    matched_phrase: str = ""
    valid_through: str | None = None
    date_posted: str | None = None
    age_days: int | None = None
    reason: str

    @field_validator("matched_phrase")
    @classmethod
    def _cap_phrase(cls, value: str) -> str:
        # Untrusted page text is data, never instructions. It is returned only in
        # this one field, and only as a short verbatim substring.
        return value[:200]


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

    @model_validator(mode="after")
    def _untrusted_always(self):
        self.untrusted_text = True
        return self


class CheckMeta(BaseModel):
    requested: int = 0
    llm_used: bool = False


class CheckRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1, max_length=25)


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
