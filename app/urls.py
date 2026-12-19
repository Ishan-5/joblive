"""URL validation and normalisation, before any network access."""
from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

MAX_URL_CHARS = 2048


class InvalidURLError(ValueError):
    """A URL failed validation. ``reason`` is machine-readable."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


def normalize_url(raw: str) -> str:
    """Return a canonical http(s) URL or raise ``InvalidURLError``.

    Normalisation is deliberately conservative: it lowercases the host, removes
    the fragment and explicit default ports, and supplies ``/`` for an empty path.
    It never guesses a path or a board from a domain.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise InvalidURLError("url_empty")
    text = raw.strip()
    if len(text) > MAX_URL_CHARS:
        raise InvalidURLError("url_too_long")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise InvalidURLError("control_characters")
    try:
        split = urlsplit(text)
    except ValueError as exc:
        raise InvalidURLError("host_invalid") from exc
    scheme = split.scheme.lower()
    if scheme not in {"http", "https"}:
        raise InvalidURLError("scheme_not_allowed")
    if split.username is not None or split.password is not None:
        raise InvalidURLError("credentials_not_allowed")
    host = split.hostname
    if not host:
        raise InvalidURLError("host_missing")
    host = host.lower()
    if any(ch.isspace() for ch in host):
        raise InvalidURLError("host_invalid")
    try:
        port = split.port
    except ValueError as exc:
        raise InvalidURLError("port_not_allowed") from exc
    if port is not None and not (1 <= port <= 65535):
        raise InvalidURLError("port_not_allowed")
    default = 443 if scheme == "https" else 80
    shown_host = f"[{host}]" if ":" in host else host
    netloc = shown_host if port in (None, default) else f"{shown_host}:{port}"
    path = split.path or "/"
    return urlunsplit((scheme, netloc, path, split.query, ""))


def source_domain(url: str) -> str:
    """Lowercase hostname, without port, for grouping and per-domain pacing."""
    return urlsplit(normalize_url(url)).hostname or ""
