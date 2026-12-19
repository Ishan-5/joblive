"""Audit one account's saved job links against joblive.

    python scripts/audit.py data/elip_links.txt

The input is one URL per line, optionally followed by ``,strong_fit``. Only that
input file is read; outputs are ``data/report.md`` and ``data/labels.csv`` (with
an empty ``my_label`` column for later human labelling).
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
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
DEFAULT_LABELS = ROOT / "data" / "labels.csv"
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


PROVEN_LIVE = "proven_live"
PROVEN_NOT_LIVE = "proven_not_live"
UNPROVEN = "unproven"
BUCKETS = (PROVEN_LIVE, PROVEN_NOT_LIVE, UNPROVEN)


def bucket(status: str) -> str:
    """Group a status into proof buckets. likely_live is unproven, never 'non-live'."""
    if status == "live":
        return PROVEN_LIVE
    if status in {"closed", "dead", "redirected_generic"}:
        return PROVEN_NOT_LIVE
    return UNPROVEN


def _percent(count: int, total: int) -> str:
    return f"{(100.0 * count / total):.1f}%" if total else "0.0%"


def _domain(url: str, result: ListingResult) -> str:
    if result.source_domain:
        return result.source_domain
    try:
        return source_domain(url)
    except InvalidURLError:
        return "invalid"


def _one_line(value: str | None) -> str:
    if not value:
        return ""
    return " ".join(value.split())[:200].replace("|", "\\|")


def _method_bucket(result: ListingResult) -> str:
    if result.status == "unknown":
        return "unknown"
    if result.method.startswith("ats."):
        return "ats api"
    if result.method == "page.jsonld_jobposting":
        return "jsonld"
    return "page heuristic"


def _has_salary(result: ListingResult) -> bool:
    meta = result.evidence.job_metadata
    if not meta or not meta.base_salary:
        return False
    s = meta.base_salary
    return bool(s.currency or s.min or s.max or s.unit)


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
        "| Domain | Checked | Live | Likely live | Closed or dead | Redirected | Unknown | Unknown rate |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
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
            f"| {counts['negative']} | {counts['redirected']} | {counts['unknown']} | "
            f"{counts['unknown']}/{len(results)} ({_percent(counts['unknown'], len(results))}) |"
        )

    strong = [r for link, r in records if link.strong_fit]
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
        f"Proven live (live): {sum(bucket(r.status) == PROVEN_LIVE for _, r in records)} "
        f"of {total} ({_percent(sum(bucket(r.status) == PROVEN_LIVE for _, r in records), total)})",
        f"Proven not live (closed + dead + redirected_generic): "
        f"{sum(bucket(r.status) == PROVEN_NOT_LIVE for _, r in records)} of {total} "
        f"({_percent(sum(bucket(r.status) == PROVEN_NOT_LIVE for _, r in records), total)})",
        f"Unproven (likely_live + unknown): "
        f"{sum(bucket(r.status) == UNPROVEN for _, r in records)} of {total} "
        f"({_percent(sum(bucket(r.status) == UNPROVEN for _, r in records), total)})",
        "",
        "Strong-fit links by bucket:",
    ]
    for name in BUCKETS:
        count = sum(bucket(r.status) == name for r in strong)
        lines.append(f"- {name}: {count} of {len(strong)} ({_percent(count, len(strong))})")
    lines += [
        "",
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

    lines += ["", "## Coverage by method", ""]
    lines += ["| Method | Count | Share |", "|---|---:|---:|"]
    for name in ("ats api", "jsonld", "page heuristic", "unknown"):
        count = sum(_method_bucket(r) == name for _, r in records)
        lines.append(f"| {name} | {count} | {_percent(count, total)} |")

    salary = sum(1 for _, r in records if _has_salary(r))
    lines += [
        "",
        f"Pages with JSON-LD salary: {salary} of {total} ({_percent(salary, total)})",
        "",
        "## Unproven and proven-not-live URLs and their evidence",
        "",
    ]
    needs_review = [(link, r) for link, r in records if bucket(r.status) != PROVEN_LIVE]
    if not needs_review:
        lines.append("None.")
    for link, result in needs_review:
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


def _save_json(path: Path, records: list[tuple[Link, ListingResult]]) -> None:
    payload = [
        {
            "url": link.url,
            "strong_fit": link.strong_fit,
            "status": result.status,
            "reason": result.evidence.reason,
            "checked_at": result.checked_at,
        }
        for link, result in records
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _load_json(path: Path) -> dict[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {row["url"]: row["status"] for row in data if isinstance(row, dict) and "url" in row}


def main(argv: list[str] | None = None, *, checker=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("links", nargs="?", default=str(DEFAULT_LINKS))
    parser.add_argument("--report", default=str(DEFAULT_REPORT))
    parser.add_argument("--labels", default=str(DEFAULT_LABELS))
    parser.add_argument("--save-json", default="")
    parser.add_argument("--prev-json", default="")
    args = parser.parse_args(argv)

    links_path = Path(args.links)
    if not links_path.is_file():
        print(f"Links file not found: {links_path}")
        return 2
    links = parse_links(links_path.read_text(encoding="utf-8"))
    records = asyncio.run(run_audit(links, checker=checker))
    report = build_report(records)

    if args.prev_json:
        prev = _load_json(Path(args.prev_json))
        newly_closed = [
            (link, result)
            for link, result in records
            if prev.get(link.url) not in (None, "closed", "dead", "redirected_generic")
            and result.status in {"closed", "dead", "redirected_generic"}
        ]
        lines = ["", "## Newly closed since previous run", ""]
        if not newly_closed:
            lines.append("None.")
        else:
            for link, result in newly_closed:
                lines.append(
                    f"- `{_one_line(link.url)}`: {prev.get(link.url, 'missing')} -> `{result.status}` ({_one_line(result.evidence.reason)})"
                )
        report = report + "\n".join(lines) + "\n"

    report_path = Path(args.report)
    labels_path = Path(args.labels)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    labels_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report, encoding="utf-8")
    with labels_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["url", "status", "reason", "my_label"])
        for link, result in records:
            writer.writerow([link.url, result.status, result.evidence.reason, ""])
    if args.save_json:
        _save_json(Path(args.save_json), records)
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
