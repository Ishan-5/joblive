"""Greenhouse, Lever (US/EU) and Ashby checks through their public APIs.

The board and id come from the exact submitted URL only. No board is inferred
from a domain, and only the four documented API hosts are ever contacted.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlsplit

from . import net
from .config import settings
from .models import Confidence, ListingResult, Status
from .results import make_result
from .urls import normalize_url

_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass(frozen=True)
class ATSRef:
    kind: str
    board: str
    id: str
    api_url: str
    api_host: str
    source_url: str


def _segments(url: str) -> list[str]:
    path = urlsplit(url).path.strip("/")
    if not path:
        return []
    return [unquote(part) for part in path.split("/")]


def parse_ats(url: str) -> ATSRef | None:
    """Return a reference only for an exact, known ATS URL shape."""
    try:
        normalised = normalize_url(url)
    except ValueError:
        return None
    split = urlsplit(normalised)
    host = (split.hostname or "").lower()
    parts = _segments(normalised)
    if not parts or not all(_SEGMENT.fullmatch(part) for part in parts):
        return None

    if host in {"boards.greenhouse.io", "job-boards.greenhouse.io"}:
        if len(parts) != 3 or parts[1] != "jobs":
            return None
        board, job_id = parts[0], parts[2]
        return ATSRef(
            "greenhouse",
            board,
            job_id,
            f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}",
            "boards-api.greenhouse.io",
            normalised,
        )
    if host in {"jobs.lever.co", "jobs.eu.lever.co"}:
        if len(parts) != 2:
            return None
        board, job_id = parts
        eu = host == "jobs.eu.lever.co"
        api_host = "api.eu.lever.co" if eu else "api.lever.co"
        return ATSRef(
            "lever_eu" if eu else "lever",
            board,
            job_id,
            f"https://{api_host}/v0/postings/{board}/{job_id}",
            api_host,
            normalised,
        )
    if host == "jobs.ashbyhq.com":
        if len(parts) != 2:
            return None
        board, job_id = parts
        return ATSRef(
            "ashby",
            board,
            job_id,
            f"https://api.ashbyhq.com/posting-api/job-board/{board}",
            "api.ashbyhq.com",
            normalised,
        )
    return None


def _title(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    for key in ("title", "text", "name"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:200]
    return ""


def _has_ashby_id(payload: Any, job_id: str) -> tuple[bool, str]:
    """Find an id in the board payload without evaluating any of its text."""
    if isinstance(payload, dict):
        for key in ("id", "jobId", "job_id"):
            if str(payload.get(key, "")).strip() == job_id:
                return True, _title(payload)
        for value in payload.values():
            found, title = _has_ashby_id(value, job_id)
            if found:
                return True, title
    elif isinstance(payload, list):
        for value in payload:
            found, title = _has_ashby_id(value, job_id)
            if found:
                return True, title
    return False, ""


def _result(
    ref: ATSRef,
    status: Status,
    confidence: Confidence,
    reason: str,
    *,
    http_status: int | None = None,
    final_url: str = "",
    phrase: str = "",
) -> ListingResult:
    return make_result(
        ref.source_url,
        status,
        confidence,
        f"ats.{ref.kind}",
        reason,
        http_status=http_status,
        final_url=final_url,
        matched_phrase=phrase,
    )


async def check_ats(ref: ATSRef) -> ListingResult:
    """Check one parsed ATS reference. Unknown never means closed."""
    try:
        fetched = await net.fetch(
            ref.api_url,
            allowed_host=ref.api_host,
            max_bytes=settings.max_response_bytes,
            timeout=settings.timeout_seconds,
        )
    except net.FetchError as exc:
        return _result(ref, "unknown", "low", exc.reason, final_url=ref.api_url)

    code = fetched.status_code
    if code == 429:
        after = fetched.retry_after if fetched.retry_after is not None else 0
        return _result(
            ref,
            "unknown",
            "low",
            f"rate_limited:{after}",
            http_status=code,
            final_url=fetched.final_url,
        )
    if 500 <= code <= 599:
        return _result(
            ref,
            "unknown",
            "low",
            f"ats_5xx:{code}",
            http_status=code,
            final_url=fetched.final_url,
        )
    if code == 404:
        if ref.kind == "ashby":
            return _result(
                ref,
                "unknown",
                "low",
                "ashby_board_not_found",
                http_status=code,
                final_url=fetched.final_url,
            )
        return _result(
            ref,
            "closed",
            "high",
            "ats_404",
            http_status=code,
            final_url=fetched.final_url,
        )
    if code != 200:
        return _result(
            ref,
            "unknown",
            "low",
            f"ats_http_{code}",
            http_status=code,
            final_url=fetched.final_url,
        )

    try:
        payload = json.loads(fetched.text)
    except (ValueError, TypeError):
        return _result(
            ref,
            "unknown",
            "low",
            "ats_invalid_json",
            http_status=code,
            final_url=fetched.final_url,
        )
    if ref.kind == "ashby":
        found, phrase = _has_ashby_id(payload, ref.id)
        return _result(
            ref,
            "live" if found else "closed",
            "high",
            "ashby_id_present" if found else "ashby_id_absent",
            http_status=code,
            final_url=fetched.final_url,
            phrase=phrase,
        )
    if not isinstance(payload, dict):
        return _result(
            ref,
            "unknown",
            "low",
            "ats_invalid_json",
            http_status=code,
            final_url=fetched.final_url,
        )
    return _result(
        ref,
        "live",
        "high",
        f"{ref.kind}_api_200",
        http_status=code,
        final_url=fetched.final_url,
        phrase=_title(payload),
    )
