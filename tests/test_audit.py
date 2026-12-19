"""Audit reporting on synthetic links. No real Elip data and no network."""
from __future__ import annotations

import asyncio
import json

from app.models import CheckResponse, JobMetadata, JobSalary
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
    assert "Proven live (live): 2 of 9 (22.2%)" in report
    assert "Proven not live (closed + dead + redirected_generic): 3 of 9 (33.3%)" in report
    assert "Unproven (likely_live + unknown): 4 of 9 (44.4%)" in report
    assert "Strong-fit links by bucket:" in report
    assert "- proven_live: 1 of 3 (33.3%)" in report
    assert "- proven_not_live: 0 of 3 (0.0%)" in report
    assert "- unproven: 2 of 3 (66.7%)" in report
    assert "Strong-fit links that are not live or likely_live" not in report
    assert "Unknown/blocked rate: 3 of 9 (33.3%)" in report
    assert "not Elip's whole catalog" in report
    assert "one account's recommendations" in report
    assert "https://one.example/jobs/4" in report
    assert "no longer accepting applications" in report
    evidence_section = report.split("## Unproven and proven-not-live URLs")[1]
    assert "https://one.example/jobs/0" not in evidence_section
    assert "## Non-live URLs" not in report
    assert "- `https://one.example/jobs/2`" in evidence_section  # likely_live is unproven


def test_report_shows_unknown_rate_method_coverage_and_salary_share():
    def record(url, status, method, reason, salary=False):
        result = make_result(url, status, "low", method, reason)
        if salary:
            result.evidence.job_metadata = JobMetadata(
                base_salary=JobSalary(currency="USD", min="10", max="20", unit="YEAR")
            )
        return audit.Link(url), result

    records = [
        record("https://a.example/jobs/1", "live", "ats.greenhouse", "api_200", True),
        record("https://a.example/jobs/2", "live", "page.jsonld_jobposting", "jsonld_valid", True),
        record("https://b.example/jobs/3", "likely_live", "page.http_text", "job_like_content"),
        record("https://b.example/jobs/4", "unknown", "page.text", "captcha"),
    ]
    report = audit.build_report(records)

    assert "| a.example | 2 | 2 | 0 | 0 | 0 | 0 | 0/2 (0.0%) |" in report
    assert "| b.example | 2 | 0 | 1 | 0 | 0 | 1 | 1/2 (50.0%) |" in report
    assert "| Method | Count | Share |" in report
    for row in (
        "| ats api | 1 | 25.0% |",
        "| jsonld | 1 | 25.0% |",
        "| page heuristic | 1 | 25.0% |",
        "| unknown | 1 | 25.0% |",
    ):
        assert row in report
    assert "Pages with JSON-LD salary: 2 of 4 (50.0%)" in report


def test_save_json_and_prev_json_report_newly_closed(tmp_path, capsys):
    links = tmp_path / "links.txt"
    links.write_text("https://a.example/jobs/1\nhttps://a.example/jobs/2\n", encoding="utf-8")
    first = tmp_path / "run-1.json"

    def first_status(url):
        return "live"

    assert (
        audit.main(
            [str(links), "--report", str(tmp_path / "r1.md"), "--labels", str(tmp_path / "l1.csv"),
             "--save-json", str(first)],
            checker=fake_checker(
                lambda url: make_result(url, first_status(url), "low", "fake", "ok"), []
            ),
        )
        == 0
    )
    capsys.readouterr()
    assert [row["status"] for row in json.loads(first.read_text(encoding="utf-8"))] == [
        "live",
        "live",
    ]

    def second_status(url):
        return "closed" if url.endswith("/2") else "live"

    assert (
        audit.main(
            [str(links), "--report", str(tmp_path / "r2.md"), "--labels", str(tmp_path / "l2.csv"),
             "--prev-json", str(first)],
            checker=fake_checker(
                lambda url: make_result(url, second_status(url), "low", "fake", "ats_404"), []
            ),
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "## Newly closed since previous run" in out
    assert "`https://a.example/jobs/2`: live -> `closed` (ats_404)" in out
    assert "https://a.example/jobs/1" not in out.split("## Newly closed since previous run")[1]


def test_report_prints_full_evidence_not_the_trimmed_snapshot(tmp_path):
    links = tmp_path / "links.txt"
    url = "https://example.com/jobs/410"
    links.write_text(url + "\n", encoding="utf-8")
    report = tmp_path / "report.md"
    snapshot = tmp_path / "run.json"

    def result_for(requested):
        return make_result(
            requested,
            "closed",
            "high",
            "page.closed_text",
            "closed_text",
            http_status=410,
            final_url="https://moved.example/gone",
            matched_phrase="this job has expired",
        )

    assert (
        audit.main(
            [str(links), "--report", str(report), "--labels", str(tmp_path / "labels.csv"),
             "--save-json", str(snapshot)],
            checker=fake_checker(result_for, []),
        )
        == 0
    )
    text = report.read_text(encoding="utf-8")
    assert "http_status: `410`" in text
    assert "final_url: `https://moved.example/gone`" in text
    assert "matched_phrase: `this job has expired`" in text
    assert "reason: `closed_text`" in text
    saved = json.loads(snapshot.read_text(encoding="utf-8"))
    assert set(saved[0]) == {"url", "strong_fit", "status", "reason", "checked_at"}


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
