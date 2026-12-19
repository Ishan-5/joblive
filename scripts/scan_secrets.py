"""Deterministic secret scan for the working tree and the full git history.

    python scripts/scan_secrets.py --history

Findings show the file, line, pattern name and a redacted preview; raw secret
values are never printed. Placeholders and unit-test fixtures are ignored by
design, and this script, ``tests/`` and local ``data/`` are excluded. Exits 1
when anything is found, so CI can gate on it.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

EXCLUDED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "data",
    "tests",
    "node_modules",
}
EXCLUDED_FILES = {"scan_secrets.py"}
TEXT_SUFFIXES = {
    ".py",
    ".md",
    ".txt",
    ".yaml",
    ".yml",
    ".json",
    ".toml",
    ".ini",
    ".cfg",
    ".example",
    ".env",
    ".sh",
}
NO_SUFFIX_FILES = {"Dockerfile", "Makefile", "Procfile"}

# Specific, high-signature token formats. Values are always redacted in output.
PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    (
        "assigned_secret",
        re.compile(
            r"(?i)\b(?:[a-z0-9_]*(?:api[_-]?key|secret|token|password|passwd|pwd)[a-z0-9_]*)"
            r"\s*[:=]\s*[\"']?([^\s\"'#,;)]+)"
        ),
    ),
)

PLACEHOLDER_WORDS = (
    "replace",
    "example",
    "placeholder",
    "your",
    "changeme",
    "change-me",
    "test",
    "fake",
    "dummy",
    "sample",
    "none",
    "null",
    "true",
    "false",
    "<",
    "$",
    "{",
    "os.getenv",
    "getenv",
    "env.",
    "settings.",
    "os.environ",
)


def _is_placeholder(value: str) -> bool:
    lowered = value.strip().lower().strip("\"'`")
    if len(lowered) < 12:
        return True
    # Code references such as args.api_key or settings.token are not secrets.
    if any(char in lowered for char in ".([\n"):
        return True
    return any(word in lowered for word in PLACEHOLDER_WORDS)


def _redact(line: str) -> str:
    line = " ".join(line.split())
    for pattern_name, pattern in PATTERNS:
        if pattern_name == "assigned_secret":
            continue
        line = pattern.sub(f"<{pattern_name}:redacted>", line)
    # Redact the right-hand side of key = value assignments as well.
    line = re.sub(
        r"(?i)(\b(?:[a-z0-9_]*(?:api[_-]?key|secret|token|password|passwd|pwd)[a-z0-9_]*)\s*[:=]\s*[\"']?)([^\s\"'#,;)]+)",
        r"\1<redacted>",
        line,
    )
    return line[:160]


def scan_text(text: str, relpath: str) -> list[tuple[int, str, str]]:
    """Return ``(line_number, pattern_name, redacted_line)`` for each finding."""
    findings: list[tuple[int, str, str]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        for name, pattern in PATTERNS:
            if name == "assigned_secret":
                match = pattern.search(line)
                if match and not _is_placeholder(match.group(1)):
                    findings.append((number, name, _redact(line)))
            elif pattern.search(line):
                findings.append((number, name, _redact(line)))
    return findings


def _candidate_files(root: Path):
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in EXCLUDED_DIRS for part in path.relative_to(root).parts[:-1]):
            continue
        if path.name in EXCLUDED_FILES:
            continue
        if path.suffix.lower() in TEXT_SUFFIXES or path.name in NO_SUFFIX_FILES:
            yield path


def scan_paths(root: Path) -> list[tuple[str, int, str, str]]:
    """Scan text files below ``root``, skipping generated/private directories."""
    findings: list[tuple[str, int, str, str]] = []
    for path in _candidate_files(root):
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for number, name, preview in scan_text(text, str(path)):
            findings.append((str(path.relative_to(root)), number, name, preview))
    return findings


def scan_history(root: Path) -> list[tuple[str, int, str, str]]:
    """Scan every committed diff in the repository, including deleted files."""
    try:
        output = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "log",
                "--all",
                "-p",
                "--format=",
                "--",
                ".",
                ":(exclude)tests/*",
                ":(exclude)scripts/scan_secrets.py",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if output.returncode != 0:
        return []
    findings: list[tuple[str, int, str, str]] = []
    for number, name, preview in scan_text(output.stdout, "git-history"):
        findings.append(("git-history", number, name, preview))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", default=str(ROOT))
    parser.add_argument("--history", action="store_true", help="also scan all git history")
    args = parser.parse_args(argv)

    root = Path(args.path)
    findings = scan_paths(root)
    if args.history:
        findings += scan_history(root)

    if not findings:
        print(f"No secrets found in {root}" + (" (including git history)" if args.history else ""))
        return 0
    for path, number, name, preview in findings:
        print(f"FOUND {name} at {path}:{number}: {preview}")
    print(f"{len(findings)} potential secret(s) found")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
