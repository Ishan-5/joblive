"""Label export and scoring. No real data or network is used."""
from __future__ import annotations

from app.models import CheckResponse
from app.results import make_result
from scripts import audit, score_labels


def checker(result_for_url):
    async def run(urls):
        return CheckResponse(
            results=[result_for_url(url) for url in urls],
            meta={"requested": len(urls)},
        )

    return run


def test_audit_writes_labels_csv_with_empty_my_label(tmp_path):
    links = tmp_path / "elip_links.txt"
    links.write_text(
        "https://example.com/jobs/1,strong_fit\nhttps://example.com/jobs/2\n",
        encoding="utf-8",
    )
    report = tmp_path / "report.md"
    labels = tmp_path / "labels.csv"

    def result_for(url):
        status = "live" if url.endswith("/1") else "unknown"
        return make_result(url, status, "low", "fake", "fake_reason")

    code = audit.main(
        [str(links), "--report", str(report), "--labels", str(labels)],
        checker=checker(result_for),
    )
    assert code == 0
    lines = labels.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "url,status,reason,my_label"
    assert lines[1] == "https://example.com/jobs/1,live,fake_reason,"
    assert lines[2] == "https://example.com/jobs/2,unknown,fake_reason,"


def test_score_labels_reports_agreement_confusion_and_false_counts(tmp_path, capsys):
    labels = tmp_path / "labels.csv"
    labels.write_text(
        "url,status,reason,my_label\n"
        "https://a.example,live,reason,live\n"
        "https://b.example,live,reason,closed\n"
        "https://c.example,likely_live,reason,closed\n"
        "https://d.example,closed,reason,live\n"
        "https://e.example,unknown,reason,unknown\n"
        "https://f.example,unknown,reason,\n",
        encoding="utf-8",
    )
    assert score_labels.main([str(labels)]) == 0
    out = capsys.readouterr().out
    assert "Agreement per status:" in out
    assert "- live: 1/2 (50.0%)" in out
    assert "- likely_live: 0/1 (0.0%)" in out
    assert "- closed: 0/1 (0.0%)" in out
    assert "- unknown: 1/1 (100.0%)" in out
    assert "Confusion table (rows=predicted, columns=my_label):" in out
    assert "live | 1 | 1 | 0" in out
    assert "False closed: 1" in out
    assert "False likely_live: 1" in out
    assert "Unfilled my_label rows: 1" in out


def test_score_labels_rejects_an_unknown_label(tmp_path, capsys):
    labels = tmp_path / "labels.csv"
    labels.write_text(
        "url,status,reason,my_label\nhttps://a.example,live,reason,maybe\n",
        encoding="utf-8",
    )
    assert score_labels.main([str(labels)]) == 2
    assert "invalid my_label" in capsys.readouterr().out.lower()
