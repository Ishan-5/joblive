"""UTC timestamps and ISO date parsing. No locale- or machine-dependent formats."""
from __future__ import annotations

from datetime import date, datetime, timezone


def utc_now() -> str:
    """Return a stable, machine-readable UTC timestamp."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_date(value: str | None) -> date | None:
    """Parse the ISO forms used by JSON-LD (date, datetime with Z or offset)."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            return datetime.fromisoformat(text[:-1] + "+00:00").date()
        parsed = datetime.fromisoformat(text)
        return parsed.date()
    except ValueError:
        pass
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def age_days(posted: date | None, today: date | None = None) -> int | None:
    """Whole days since posting, never negative (clock skew must not invent age)."""
    if posted is None:
        return None
    today = today or datetime.now(timezone.utc).date()
    return max(0, (today - posted).days)
