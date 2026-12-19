"""Packaging: deployment config, smoke check, secret scan and no LLM deps."""
from __future__ import annotations

from pathlib import Path

from scripts import scan_secrets, smoke

ROOT = Path(__file__).resolve().parent.parent


class FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text or str(payload)

    def json(self):
        return self._payload


class FakeClient:
    """A smoke client with canned responses; no network is used."""

    def __init__(self, broken: bool = False):
        self.broken = broken
        self.calls: list[tuple[str, str]] = []

    def get(self, path: str, **kwargs):
        self.calls.append(("GET", path))
        if path == "/v1/health":
            if self.broken:
                return FakeResponse(500, {"code": "down"})
            return FakeResponse(
                200,
                {
                    "status": "ok",
                    "deterministic": True,
                    "llm_used": False,
                    "max_urls": 25,
                },
            )
        if path == "/.well-known/mcp/server-card.json":
            return FakeResponse(200, {"tools": [{"name": "check_job_listings"}]})
        if path == "/llms.txt":
            return FakeResponse(200, text="check_job_listings")
        return FakeResponse(404)

    def post(self, path: str, **kwargs):
        self.calls.append(("POST", path))
        return FakeResponse(
            200,
            {
                "results": [
                    {
                        "url": "ftp://example.com/job",
                        "status": "unknown",
                        "untrusted_text": True,
                        "evidence": {"reason": "invalid_url:scheme_not_allowed"},
                    }
                ],
                "summary": {"unknown": 1},
                "cache_ttl_hint_seconds": 21600,
            },
        )


def test_smoke_checks_health_discovery_and_a_no_network_check(capsys):
    client = FakeClient()
    ok = smoke.run_smoke(client=client, api_key="")
    out = capsys.readouterr().out
    assert ok is True
    assert ("GET", "/v1/health") in client.calls
    assert ("GET", "/.well-known/mcp/server-card.json") in client.calls
    assert ("GET", "/llms.txt") in client.calls
    assert ("POST", "/v1/check-listings") in client.calls
    assert "health" in out
    assert "server-card" in out
    assert "check-listings" in out


def test_smoke_fails_loudly_when_health_is_down(capsys):
    assert smoke.run_smoke(client=FakeClient(broken=True)) is False
    assert "FAIL" in capsys.readouterr().out


def test_smoke_sends_the_optional_bearer_key():
    class AuthClient(FakeClient):
        def post(self, path: str, **kwargs):
            self.headers = kwargs.get("headers", {})
            return super().post(path, **kwargs)

    client = AuthClient()
    smoke.run_smoke(client=client, api_key="local-test-key")
    assert client.headers["Authorization"] == "Bearer local-test-key"


def test_secret_scan_finds_real_looking_keys_but_not_placeholders():
    text = (
        "OPENAI_API_KEY = \"sk-abcdefghijklmnopqrstuvwxyz0123456789\"\n"
        "JOBLIVE_API_KEY=replace-me-placeholder\n"
        "token = 'ghp_abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMN'\n"
        "AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE\n"
        "password = \"hunter2-hunter2-hunter2\"\n"
    )
    findings = scan_secrets.scan_text(text, "notes.txt")
    names = {name for _, name, _ in findings}
    assert "openai_key" in names
    assert "github_token" in names
    assert "aws_key" in names
    assert "assigned_secret" in names
    assert 2 not in {line for line, _, _ in findings}  # placeholder is not a finding
    assert not any("placeholder" in preview.lower() for _, _, preview in findings)


def test_secret_scan_cleans_the_repository_and_its_history():
    assert scan_secrets.scan_paths(ROOT) == []
    assert scan_secrets.scan_history(ROOT) == []


def test_secret_scan_cli_exit_codes(tmp_path, capsys):
    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "readme.md").write_text("# Demo\nNothing secret here.\n", encoding="utf-8")
    assert scan_secrets.main([str(clean)]) == 0
    assert "No secrets found" in capsys.readouterr().out

    dirty = tmp_path / "dirty"
    dirty.mkdir()
    (dirty / "key.txt").write_text(
        "OPENAI_API_KEY = \"sk-abcdefghijklmnopqrstuvwxyz0123456789\"\n",
        encoding="utf-8",
    )
    assert scan_secrets.main([str(dirty)]) == 1
    assert "sk-" not in capsys.readouterr().out  # redacted


def test_deployment_files_exist_with_required_settings():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "USER appuser" in dockerfile
    assert "EXPOSE 8000" in dockerfile
    assert "COPY requirements.txt" in dockerfile
    assert "root" not in dockerfile.split("USER appuser")[1]

    render = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert "healthCheckPath: /v1/health" in render
    assert 'key: TRUST_PROXY' in render and 'value: "1"' in render
    assert "key: JOBLIVE_API_KEY" in render and "sync: false" in render

    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "JOBLIVE_API_KEY=" in example
    assert "TRUST_PROXY=" in example
    assert "OPENAI_API_KEY" not in example

    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pytest -q" in ci
    assert "scan_secrets.py --history" in ci
    assert "docker build" in ci
    assert "fetch-depth: 0" in ci  # history needs full refs

    assert not (ROOT / "LICENSE").exists()
    assert not (ROOT / "LICENSE.md").exists()


def test_no_llm_provider_dependencies_or_keys():
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    for banned in ("openai", "anthropic", "langchain", "google-generativeai", "litellm"):
        assert banned not in requirements
    config = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
    assert "OPENAI_API_KEY" not in config
    assert "ANTHROPIC_API_KEY" not in config
