"""robots.txt compliance, cached per origin.

A disallowed path is never fetched: the caller returns ``unknown`` with reason
``robots_disallowed``. An unreachable or malformed robots.txt fails open (the
conventional behaviour) and is documented in docs/LIMITS.md.
"""
from __future__ import annotations

import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from . import net
from .config import settings
from .urls import normalize_url

_cache: dict[str, tuple[float, RobotFileParser | None]] = {}


async def fetch_robots(url: str) -> net.FetchResult:
    """Separate hook so tests can mock robots without mocking page fetches."""
    return await net.fetch(url)


def _parse(text: str) -> RobotFileParser:
    parser = RobotFileParser()
    parser.parse(text.splitlines())
    return parser


async def is_allowed(url: str) -> tuple[bool, str]:
    """Return ``(allowed, reason)`` for one normalised URL."""
    normalised = normalize_url(url)
    split = urlsplit(normalised)
    origin = f"{split.scheme}://{split.netloc}"
    path = split.path or "/"
    cached = _cache.get(origin)
    if cached and cached[0] > time.monotonic():
        parser = cached[1]
    else:
        parser = None
        try:
            fetched = await fetch_robots(f"{origin}/robots.txt")
            if fetched.status_code == 200 and not fetched.truncated:
                parser = _parse(fetched.text)
        except net.FetchError:
            parser = None
        _cache[origin] = (time.monotonic() + settings.robots_cache_seconds, parser)

    if parser is None:
        return True, ""
    if parser.can_fetch(settings.user_agent, path):
        return True, ""
    return False, "robots_disallowed"
