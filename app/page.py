"""Generic, deterministic page checks for any job URL.

There is no LLM here: page text is untrusted data and is only scanned for fixed
closed/job signals. At most one short verbatim closed-text match is returned
(max 200 chars); callers must treat returned strings as untrusted data.
"""
from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urlsplit

from . import net, robots, timeutil
from .models import ListingResult
from .results import make_result

CLOSED_PATTERNS = (
    re.compile(r"no\s+longer\s+accepting\s+applications", re.I),
    re.compile(r"position\s+has\s+been\s+filled", re.I),
    re.compile(r"job\s+not\s+found", re.I),
    re.compile(r"this\s+job\s+has\s+expired", re.I),
    re.compile(r"this\s+position\s+is\s+closed", re.I),
    re.compile(r"posting\s+is\s+no\s+longer\s+available", re.I),
)
CAPTCHA_MARKERS = (
    "captcha",
    "recaptcha",
    "hcaptcha",
    "cf-challenge",
    "are you a robot",
    "verify you are human",
)
JS_MARKERS = ("enable javascript", "javascript is required", "requires javascript")
LOGIN_MARKERS = (
    "sign in to continue",
    "log in to view",
    "please sign in",
    "login to view",
    "member access only",
)
JOB_SIGNALS = (
    "apply",
    "apply now",
    "job description",
    "responsibilities",
    "qualifications",
    "requirements",
    "full-time",
    "part-time",
    "employment",
    "salary",
    "location",
    "remote",
    "hiring",
    "position",
    "career",
    "job",
)
# "likely_live" needs at least three distinct signals and at least one signal
# that describes a role, not just a generic word such as "apply", "remote",
# "hiring" or "jobs". Search/careers indexes contain those generic words in
# bulk, so they must not be mistaken for a single posting.
NON_GENERIC_SIGNALS = frozenset(
    {"job description", "responsibilities", "qualifications", "requirements"}
)
GENERIC_MARKERS = (
    "search",
    "jobs",
    "careers",
    "opportunities",
    "openings",
    "all-jobs",
)
LOGIN_HOST_MARKERS = ("login", "signin", "auth", "accounts", "sso")
LOGIN_PATH_MARKERS = ("login", "signin", "sign-in", "auth", "sso", "verify")

_JSONLD_SCRIPT = re.compile(
    r"<script\b[^>]*\btype\s*=\s*[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.I | re.S,
)


class _VisibleText(HTMLParser):
    """Collect rendered text only. Scripts, styles and comments are ignored."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag.lower() in {"script", "style", "noscript"}:
            self._skip += 1

    def handle_endtag(self, tag):
        if tag.lower() in {"script", "style", "noscript"} and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        return "".join(self.parts)


def visible_text(markup: str) -> str:
    parser = _VisibleText()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:
        # Malformed HTML is untrusted data; fall back to a plain unescape.
        return html.unescape(markup)
    return parser.text()


def _objects(value):
    """Yield every dict in a JSON-LD payload, deterministically in document order."""
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _objects(item)
    elif isinstance(value, list):
        for item in value:
            yield from _objects(item)


def jsonld_jobpostings(markup: str) -> list[dict]:
    found: list[dict] = []
    for match in _JSONLD_SCRIPT.finditer(markup):
        try:
            payload = json.loads(match.group(1))
        except (ValueError, TypeError):
            continue
        for obj in _objects(payload):
            types = obj.get("@type")
            types = types if isinstance(types, list) else [types]
            if any(isinstance(t, str) and t.lower() == "jobposting" for t in types):
                found.append(obj)
    return found


def _text(value: object) -> str:
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, dict):
        for key in ("name", "text", "@value", "value", "unitText"):
            item = value.get(key)
            if isinstance(item, (str, int, float)) and not isinstance(item, bool):
                text = str(item).strip()
                if text:
                    return text
    if isinstance(value, list):
        for item in value:
            text = _text(item)
            if text:
                return text
    return ""


EMPLOYMENT_TYPES = frozenset(
    {
        "FULL_TIME",
        "PART_TIME",
        "CONTRACTOR",
        "TEMPORARY",
        "INTERN",
        "VOLUNTEER",
        "PER_DIEM",
        "OTHER",
    }
)
SALARY_UNITS = frozenset({"HOUR", "DAY", "WEEK", "MONTH", "YEAR"})
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


def _employment_type(value: object) -> str | None:
    """Only schema.org enum values (or a list of them); anything else is null."""
    if isinstance(value, list):
        tokens = [_employment_type(item) for item in value]
        if not tokens or any(token is None for token in tokens):
            return None
        return ", ".join(tokens)  # type: ignore[arg-type]
    token = _text(value).strip().upper()
    return token if token in EMPLOYMENT_TYPES else None


def _currency(value: object) -> str | None:
    text = _text(value).strip()
    return text if _CURRENCY.fullmatch(text) else None


def _amount(value: object) -> str | None:
    """Numbers and numeric strings only; booleans and free text are null."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return str(value)
    text = _text(value).strip()
    return text if _NUMBER.fullmatch(text) else None


def _salary_unit(value: object) -> str | None:
    text = _text(value).strip()
    return text if text in SALARY_UNITS else None


def _salary(posting: dict) -> "JobSalary | None":
    from .models import JobSalary

    base = posting.get("baseSalary")
    if not isinstance(base, dict):
        return None
    value = base.get("value")
    if not isinstance(value, dict):
        value = base if any(k in base for k in ("minValue", "maxValue", "value")) else {}
    single = value.get("value")
    out = {
        "currency": _currency(base.get("currency") or value.get("currency")),
        "min": _amount(value["minValue"] if "minValue" in value else single),
        "max": _amount(value["maxValue"] if "maxValue" in value else single),
        "unit": _salary_unit(value.get("unitText") or base.get("unitText")),
    }
    if all(item is None for item in out.values()):
        return None
    return JobSalary(**out)


def _is_remote(posting: dict) -> bool | None:
    loc_type = posting.get("jobLocationType")
    if isinstance(loc_type, str):
        return "telecommute" in loc_type.lower()
    if isinstance(loc_type, list):
        return any(isinstance(v, str) and "telecommute" in v.lower() for v in loc_type)
    return None


def extract_job_metadata(posting: dict) -> "JobMetadata | None":
    """Extract a few safe JSON-LD fields from the same fetch. Never raises."""
    from .models import JobMetadata

    try:
        meta = JobMetadata(
            base_salary=_salary(posting),
            employment_type=_employment_type(posting.get("employmentType")),
            is_remote=_is_remote(posting),
        )
        if meta.base_salary is None and meta.employment_type is None and meta.is_remote is None:
            return None
        return meta
    except Exception:
        return None


def _segments(url: str) -> list[str]:
    return [part for part in urlsplit(url).path.strip("/").split("/") if part]


def _is_login_url(final_url: str) -> bool:
    split = urlsplit(final_url)
    host = (split.hostname or "").lower()
    return any(marker in host for marker in LOGIN_HOST_MARKERS) or any(
        marker in part.lower() for part in _segments(final_url) for marker in LOGIN_PATH_MARKERS
    )


def _is_generic_redirect(original: str, final: str) -> bool:
    # The id is the last non-generic path segment of the submitted URL. If it
    # survives the redirect, this is the same posting on another path or host.
    generic_words = {"jobs", "job", "careers", "career", "p", "postings"}
    original_ids = [
        part for part in _segments(original) if part.lower() not in generic_words
    ]
    final_segments = [part.lower() for part in _segments(final)]
    if original_ids and any(part.lower() in final_segments for part in original_ids):
        return False
    split = urlsplit(final)
    haystack = f"{split.path} {split.query}".lower()
    return any(marker in haystack for marker in GENERIC_MARKERS)


def _result(
    url: str,
    status: str,
    confidence: str,
    method: str,
    reason: str,
    fetched,
    **extra,
) -> ListingResult:
    return make_result(
        url,
        status,  # type: ignore[arg-type]
        confidence,  # type: ignore[arg-type]
        method,
        reason,
        http_status=fetched.status_code,
        final_url=fetched.final_url,
        **extra,
    )


async def check_page(url: str) -> ListingResult:
    """Check one non-ATS URL. Unknown is used whenever proof is not possible."""
    allowed, reason = await robots.is_allowed(url)
    if not allowed:
        return make_result(url, "unknown", "low", "page.robots", reason)

    try:
        fetched = await net.fetch(url)
    except net.FetchError as exc:
        return make_result(url, "unknown", "low", "page.fetch", exc.reason)

    status_code = fetched.status_code
    if status_code in {404, 410}:
        return _result(url, "dead", "high", "page.http", f"http_{status_code}", fetched)
    if status_code in {401, 403}:
        return _result(url, "unknown", "low", "page.http", f"http_{status_code}", fetched)
    if status_code == 429:
        after = fetched.retry_after if fetched.retry_after is not None else 0
        return _result(url, "unknown", "low", "page.http", f"rate_limited:{after}", fetched)
    if 500 <= status_code <= 599:
        return _result(url, "unknown", "low", "page.http", f"http_5xx:{status_code}", fetched)
    if fetched.truncated:
        return _result(url, "unknown", "low", "page.fetch", "response_too_large", fetched)
    if status_code != 200:
        if 300 <= status_code <= 399:
            return _result(url, "unknown", "low", "page.http", "unexpected_redirect", fetched)
        return _result(url, "unknown", "low", "page.http", f"http_{status_code}", fetched)

    final_url = fetched.final_url
    if _is_login_url(final_url):
        return _result(url, "unknown", "low", "page.http", "login_redirect", fetched)
    if fetched.redirected and _is_generic_redirect(url, final_url):
        return _result(
            url,
            "redirected_generic",
            "medium",
            "page.redirect",
            "redirected_to_generic",
            fetched,
        )

    text = visible_text(fetched.text)
    lowered = text.lower()
    if any(marker in lowered for marker in CAPTCHA_MARKERS):
        return _result(url, "unknown", "low", "page.text", "captcha", fetched)

    postings = jsonld_jobpostings(fetched.text)
    now = timeutil.parse_datetime(timeutil.utc_now()) or datetime.now(timezone.utc)
    today = now.date()
    for posting in postings:
        valid_through = posting.get("validThrough")
        # Compare timestamps, not just dates: "validThrough": "2026-12-19T11:00:00Z"
        # is already expired at noon on that day. A date-only value means end of day.
        expired = timeutil.parse_datetime(valid_through if isinstance(valid_through, str) else None)
        if expired and expired < now:
            return _result(
                url,
                "closed",
                "high",
                "page.jsonld_jobposting",
                "valid_through_past",
                fetched,
                valid_through=valid_through,
                job_metadata=extract_job_metadata(posting),
            )

    for pattern in CLOSED_PATTERNS:
        match = pattern.search(text)
        if match:
            return _result(
                url,
                "closed",
                "high",
                "page.closed_text",
                "closed_text",
                fetched,
                matched_phrase=match.group(0),
            )

    if any(marker in lowered for marker in LOGIN_MARKERS):
        return _result(url, "unknown", "low", "page.text", "login_wall", fetched)
    if "<noscript" in fetched.text.lower() or any(marker in lowered for marker in JS_MARKERS):
        return _result(url, "unknown", "low", "page.text", "javascript_required", fetched)
    # A real posting has more than a sentence of rendered text; a near-empty
    # shell is a JavaScript-only page, not evidence of a live job.
    if len(text.strip()) < 40:
        return _result(url, "unknown", "low", "page.text", "near_empty_body", fetched)

    posted_raw = postings[0].get("datePosted") if postings else None
    posted_raw = posted_raw if isinstance(posted_raw, str) else None
    posted = timeutil.parse_date(posted_raw)
    valid_through = postings[0].get("validThrough") if postings else None
    valid_through = valid_through if isinstance(valid_through, str) else None
    metadata = extract_job_metadata(postings[0]) if postings else None
    dates = {
        "date_posted": posted_raw,
        "age_days": timeutil.age_days(posted, today),
        "valid_through": valid_through,
        "job_metadata": metadata,
    }
    if postings:
        return _result(
            url,
            "live",
            "high",
            "page.jsonld_jobposting",
            "jsonld_jobposting_valid",
            fetched,
            **dates,
        )
    signals = {signal for signal in JOB_SIGNALS if signal in lowered}
    if len(signals) >= 3 and signals & NON_GENERIC_SIGNALS:
        return _result(url, "likely_live", "medium", "page.http_text", "job_like_content", fetched)
    return _result(url, "unknown", "low", "page.text", "no_job_signals", fetched)
