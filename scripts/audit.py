"""Audit one account's saved job links against joblive.

    python scripts/audit.py data/elip_links.txt

The input is one URL per line, optionally followed by ``,strong_fit``. Only that
input file and the generated report are opened; nothing else under ``data/`` is
read. The report is terminal output plus ``data/report.md`` by default.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402
from app.models import CheckResponse, ListingResult  # noqa: E402
from app.results import make_result  # noqa: E402
from app.urls import InvalidURLError, source_domain  # noqa: E402

DEFAULT_LINKS = ROOT / "data" / "elip_links.txt"
DEFAULT_REPORT = ROOT / "data" / "report.md"
BLOCKED_HINTS = (
    "captcha",
    "login_",
    "javascript_required",
    "near_empty_body",
    "robots_disallowed",
    "rate_limited",
    "timeout",
    "http_401",
    "http_403",
    "http_429",
    "http_5xx",
    "ssrf_blocked",
)


@dataclass(frozen=True)
class Link:
    url: str
    strong_fit: bool = False


def parse_links(text: str) -> list[Link]:
    """Parse one URL per line with an optional ``,strong_fit`` marker."""
    links: list[Link] = []
    for line in text.splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        url, comma, marker = raw.partition(",")
        url = url.strip()
        if not url:
            continue
        links.append(Link(url, bool(comma and marker.strip().lower() == "strong_fit")))
    return links


async def run_audit(
    links: list[Link],
    checker: Callable[[list[str]], Any] | None = None,
) -> list[tuple[Link, ListingResult]]:
    """Check links in batches of 25, isolating batch and per-URL failures."""
    if checker is None:
        from app.service import check_job_listings

        checker = check_job_listings

    records: list[tuple[Link, ListingResult]] = []
    for start in range(0, len(links), settings.max_urls):
        batch = links[start : start + settings.max_urls]
        try:
            response = await checker([link.url for link in batch])
        except Exception as exc:
            response = CheckResponse(
                results=[
                    make_result(
                        link.url,
                        "unknown",
                        "low",
                        "audit",
                        f"check_error:{type(exc).__name__}",
                    )
                    for link in batch
                ]
            )
        for link, result in zip(batch, response.results):
            records.append((link, result))
    return records


def _percent(count: int, total: int) -> str:
    return f"{(100.0 * count / total):.1f}%" if total else "0.0%"


def _domain(url: str, result: ListingResult) -> str:
    if result.source_domain:
        return result.source_domain
    try:
        return source_domain(url)
    except InvalidURLError:
        return "invalid"


def _one_line(value: str) -> str:
    return " ".join(value.split())[:200].replace("|", "\\|")


def build_report(records: list[tuple[Link, ListingResult]]) -> str:
    """Build the honest, point-in-time report from mocked or real results."""
    total = len(records)
    domains: dict[str, list[ListingResult]] = {}
    for link, result in records:
        domains.setdefault(_domain(link.url, result), []).append(result)

    lines = [
        "# Job link audit",
        "",
        f"Sample size: {total}",
        "",
        "This is one account's recommendations and a point-in-time check, not "
        "Elip's whole catalog.",
        "",
        "## By domain",
        "",
        "| Domain | Checked | Live | Likely live | Closed or dead | Redirected | Unknown |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for domain, results in domains.items():
        counts = {
            "live": sum(r.status == "live" for r in results),
            "likely_live": sum(r.status == "likely_live" for r in results),
            "negative": sum(r.status in {"closed", "dead"} for r in results),
            "redirected": sum(r.status == "redirected_generic" for r in results),
            "unknown": sum(r.status == "unknown" for r in results),
        }
        lines.append(
            f"| {domain} | {len(results)} | {counts['live']} | {counts['likely_live']} "
            f"| {counts['negative']} | {counts['redirected']} | {counts['unknown']} |"
        )

    strong = [r for link, r in records if link.strong_fit]
    strong_not_good = [
        r for r in strong if r.status not in {"live", "likely_live"}
    ]
    unknown = [r for _, r in records if r.status == "unknown"]
    blocked = [
        r
        for r in unknown
        if any(hint in r.evidence.reason for hint in BLOCKED_HINTS)
    ]
    unknown_or_blocked = {id(r) for r in unknown} | {id(r) for r in blocked}

    lines += [
        "",
        "## Coverage and honesty",
        "",
        f"Strong-fit links that are not live or likely_live: "
        f"{len(strong_not_good)} of {len(strong)} ({_percent(len(strong_not_good), len(strong))})",
        f"Unknown results: {len(unknown)} of {total} ({_percent(len(unknown), total)})",
        f"Blocked/unavailable results: {len(blocked)} of {total} ({_percent(len(blocked), total)})",
        f"Unknown/blocked rate: {len(unknown_or_blocked)} of {total} "
        f"({_percent(len(unknown_or_blocked), total)})",
        "",
        "unknown means unchecked, never live. A point-in-time check: re-check "
        "before presenting a link, and cache with `checked_at`.",
    ]

    stamps = sorted({r.checked_at for _, r in records})
    if stamps:
        lines += ["", f"Checked at (UTC): {stamps[0]} to {stamps[-1]}"]

    lines += ["", "## Non-live URLs and their evidence", ""]
    non_live = [(link, r) for link, r in records if r.status != "live"]
    if not non_live:
        lines.append("None.")
    for link, result in non_live:
        evidence = result.evidence
        lines += [
            f"- `{_one_line(link.url)}`",
            f"  - status: `{result.status}`; reason: `{_one_line(evidence.reason)}`; "
            f"http_status: `{evidence.http_status}`",
            f"  - final_url: `{_one_line(evidence.final_url)}`; "
            f"matched_phrase: `{_one_line(evidence.matched_phrase)}`",
            f"  - checked_at: `{result.checked_at}`",
        ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None, *, checker=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("links", nargs="?", default=str(DEFAULT_LINKS))
    parser.add_argument("--report", default=str(DEFAULT_REPORT))
    args = parser.parse_args(argv)

    links_path = Path(args.links)
    if not links_path.is_file():
        print(f"Links file not found: {links_path}")
        return 2
    links = parse_links(links_path.read_text(encoding="utf-8"))
    records = asyncio.run(run_audit(links, checker=checker))
    report = build_report(records)

    report_path = Path(args.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
