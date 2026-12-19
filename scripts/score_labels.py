"""Score a filled data/labels.csv exported by scripts/audit.py.

    python scripts/score_labels.py data/labels.csv

Fill ``my_label`` with one of ``live``, ``closed`` or ``unknown`` first. The
script prints agreement per predicted status, a confusion table, and the two
error counts worth acting on: false-closed and false-likely_live.
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.models import STATUSES  # noqa: E402

LABELS = ("live", "closed", "unknown")
NEGATIVE = {"closed", "dead", "redirected_generic"}
# Likely_live is a guess that a link is open, so it agrees with "live".
EXPECTED = {
    "live": "live",
    "likely_live": "live",
    "closed": "closed",
    "dead": "closed",
    "redirected_generic": "closed",
    "unknown": "unknown",
}


def _percent(count: int, total: int) -> str:
    return f"{(100.0 * count / total):.1f}%" if total else "0.0%"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels", nargs="?", default=str(ROOT / "data" / "labels.csv"))
    args = parser.parse_args(argv)

    path = Path(args.labels)
    if not path.is_file():
        print(f"Labels file not found: {path}")
        return 2

    rows: list[tuple[str, str]] = []
    unfilled = 0
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            label = (row.get("my_label") or "").strip().lower()
            if not label:
                unfilled += 1
                continue
            if label not in LABELS:
                print(f"Invalid my_label {label!r}; expected live, closed or unknown")
                return 2
            rows.append(((row.get("status") or "").strip(), label))

    print("Agreement per status:")
    for status in STATUSES:
        group = [label for predicted, label in rows if predicted == status]
        matches = sum(EXPECTED.get(status) == label for label in group)
        print(f"- {status}: {matches}/{len(group)} ({_percent(matches, len(group))})")

    print("Confusion table (rows=predicted, columns=my_label):")
    print("status | live | closed | unknown")
    for status in STATUSES:
        counts = {label: 0 for label in LABELS}
        for predicted, label in rows:
            if predicted == status:
                counts[label] += 1
        print(f"{status} | {counts['live']} | {counts['closed']} | {counts['unknown']}")

    false_closed = sum(
        1 for predicted, label in rows if predicted in NEGATIVE and label == "live"
    )
    false_likely = sum(
        1 for predicted, label in rows if predicted == "likely_live" and label == "closed"
    )
    print(f"False closed: {false_closed}")
    print(f"False likely_live: {false_likely}")
    print(f"Unfilled my_label rows: {unfilled}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
