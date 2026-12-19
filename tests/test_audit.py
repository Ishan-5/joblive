"""Audit reporting on synthetic links. No real Elip data and no network."""
from __future__ import annotations

import asyncio

from app.models import CheckResponse
from app.results import make_result
from scripts import audit


def fake_checker(result_for_url, batches):
    async def checker(urls):
        batches.append(len(urls))
        return CheckResponse(
            results=[result_for_url(url) for url in urls],
            meta={"requested": len(urls)},
        )

    return checker


def test_parse_links_marks_strong_fit():
    text = (
        "https://example.com/jobs/1\n"
        "https://example.com/jobs/2,strong_fit\n"
        "https://example.com/jobs/3, STRONG_FIT \n"
        "\n# comment\n"
    )
    links = audit.parse_links(text)
    assert [(link.url, link.strong_fit) for link in links] == [
        ("https://example.com/jobs/1", False),
        ("https://example.com/jobs/2", True),
        ("https://example.com/jobs/3", True),
    ]


def test_batches_are_capped_at_25():
    batches = []

    def result_for(url):
        return make_result(url, "live", "high", "fake", "fake_reason")

    links = [audit.Link(f"https://example.com/jobs/{i}", i == 0) for i in range(60)]
    records = asyncio.run(audit.run_audit(links, fake_checker(result_for, batches)))
    assert batches == [25, 25, 10]
    assert len(records) == 60


def test_report_counts_coverage_and_lists_non_live_evidence():
    statuses = [
        "live",
        "live",
        "likely_live",
        "closed",
        "dead",
        "redirected_generic",
        "unknown",
        "unknown",
    ]
    links = [
        audit.Link(f"https://one.example/jobs/{i}", i in {0, 6})
        for i in range(len(statuses))
    ] + [audit.Link("https://two.example/jobs/9", True)]

    def result_for(url):
        index = int(url.rsplit("/", 1)[-1])
        status = statuses[index] if "one.example" in url else "unknown"
        return make_result(
            url,
            status,
            "low",
            "fake",
            "captcha" if status == "unknown" else "fake_reason",
            http_status=200,
            final_url=url,
            matched_phrase="no longer accepting applications",
        )

    records = asyncio.run(
        audit.run_audit(links, fake_checker(result_for, []))
    )
    report = audit.build_report(records)

    assert "# Job link audit" in report
    assert "Sample size: 9" in report
    assert "| Domain | Checked | Live | Likely live | Closed or dead | Redirected | Unknown |" in report
    assert "| one.example | 8 | 2 | 1 | 2 | 1 | 2 |" in report
    assert "Strong-fit links that are not live or likely_live: 2 of 3 (66.7%)" in report
    assert "Unknown/blocked rate: 3 of 9 (33.3%)" in report
    assert "not Elip's whole catalog" in report
    assert "one account's recommendations" in report
    assert "https://one.example/jobs/4" in report
    assert "no longer accepting applications" in report
    assert "https://one.example/jobs/0" not in report.split("## Non-live URLs")[1]


def test_audit_errors_are_isolated(capsys):
    async def broken(urls):
        raise RuntimeError("checker exploded")

    records = asyncio.run(
        audit.run_audit([audit.Link("https://example.com/jobs/1", False)], broken)
    )
    assert records[0][1].status == "unknown"
    assert records[0][1].evidence.reason == "check_error:RuntimeError"
    assert "checker exploded" not in audit.build_report(records)


def test_main_writes_report_to_the_given_path(tmp_path, capsys):
    links = tmp_path / "elip_links.txt"
    links.write_text("https://example.com/jobs/1,strong_fit\n", encoding="utf-8")
    report = tmp_path / "report.md"

    def result_for(url):
        return make_result(url, "live", "high", "fake", "fake_reason")

    code = audit.main(
        [str(links), "--report", str(report)],
        checker=fake_checker(result_for, []),
    )
    assert code == 0
    assert "Sample size: 1" in report.read_text(encoding="utf-8")
    assert "Sample size: 1" in capsys.readouterr().out


def test_main_reports_a_missing_links_file(tmp_path, capsys):
    code = audit.main([str(tmp_path / "missing.txt")])
    assert code == 2
    assert "not found" in capsys.readouterr().out.lower()


def test_audit_has_no_import_from_reporank():
    source = audit.__file__
    text = open(source, encoding="utf-8").read()
    assert "from app" in text
    assert "elip_ai" not in text
