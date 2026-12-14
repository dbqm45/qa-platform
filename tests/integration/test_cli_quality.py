"""`qa test` / `qa rerun` / `qa execution upload` upload runs to DI Quality.

A local service on 127.0.0.1 checks every request as DI Quality does (path,
bearer token, body fields) and answers 201 for a new run, 200 for one sent again.
"""

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from typer.testing import Result

from tests.integration.test_cli_pdi import _execution_ids, _head, _qa, api_project, project  # noqa: F401

TOKEN = "dqu_" + "q" * 43


@dataclass
class FakeQuality:
    url: str
    answer: int | None = None
    """A fixed answer; by default 201 for a new run and 200 for one sent again."""
    runs: dict[str, dict[str, Any]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


@pytest.fixture
def quality_service() -> Iterator[FakeQuality]:
    fake = FakeQuality(url="")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["content-length"]))
            status, answer = 401, {"error": "the upload token is unknown, revoked or expired"}
            try:
                assert self.path == "/api/v1/executions", self.path
                assert self.headers["content-type"] == "application/json"
                if self.headers["authorization"] == f"Bearer {TOKEN}":
                    run = json.loads(body)
                    assert set(run) <= {"results", "report_html", "junit_xml", "context"}
                    assert run["results"]["schema_version"] == 1
                    assert run["report_html"].lstrip().lower().startswith("<!doctype html")
                    run_id = run["results"]["execution"]["id"]
                    status = fake.answer or (200 if run_id in fake.runs else 201)
                    if status in (200, 201):
                        fake.runs[run_id] = run
                        answer = {"url": f"{fake.url}/o/acme/p/shop/e/{run_id}"}
                    else:
                        answer = {"error": "refused"}
            except Exception as error:
                fake.problems.append(repr(error))
                status, answer = 400, {"error": "bad request"}
            data = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            if status == 429:
                self.send_header("retry-after", "60")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    fake.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def shop(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: F811
    for name in ("QA_QUALITY_URL", "QA_QUALITY_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    return project


@pytest.fixture
def configured(
    shop: Path, quality_service: FakeQuality, monkeypatch: pytest.MonkeyPatch
) -> FakeQuality:
    monkeypatch.setenv("QA_QUALITY_URL", quality_service.url)
    monkeypatch.setenv("QA_QUALITY_TOKEN", TOKEN)
    return quality_service


def _no_token(result: Result) -> None:
    assert TOKEN not in result.output and TOKEN not in result.stderr


def test_every_execution_is_uploaded_after_qa_test(shop: Path, configured: FakeQuality) -> None:
    result = _qa("test", "-s", "orders.feature", "--change", "CHG-12", "--item", "TSK-57")

    assert result.exit_code == 1, result.output  # a test failed; uploading does not change it
    assert configured.problems == []
    ids = _execution_ids(result.output)
    assert sorted(configured.runs) == sorted(ids)
    run = configured.runs[ids[0]]
    assert run["context"] == {
        "repo": "acme/shop",
        "commit": _head(shop),
        "change": "CHG-12",
        "items": ["TSK-57"],
    }
    assert "<testsuite" in run["junit_xml"]
    assert "bob-password" not in json.dumps(configured.runs)  # masked like in the report
    assert result.output.count("quality: uploaded ") == 2
    assert f"{configured.url}/o/acme/p/shop/e/{ids[0]}" in result.output
    _no_token(result)


def test_nothing_is_uploaded_when_not_configured(shop: Path, quality_service: FakeQuality) -> None:
    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert quality_service.runs == {} and "quality" not in result.output


def test_no_upload(shop: Path, configured: FakeQuality) -> None:
    result = _qa("test", "-s", "health.feature", "--no-upload")

    assert result.exit_code == 0, result.output
    assert configured.runs == {} and "quality" not in result.output


def test_upload_without_configuration_is_reported(shop: Path) -> None:
    result = _qa("test", "-s", "health.feature", "--upload")

    assert result.exit_code == 0
    assert "quality: not uploaded: set QA_QUALITY_URL and QA_QUALITY_TOKEN" in result.stderr


def test_half_a_configuration_is_reported(shop: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QA_QUALITY_TOKEN", TOKEN)

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0
    assert "quality: not uploaded: QA_QUALITY_TOKEN is set but QA_QUALITY_URL is not" in (
        result.stderr
    )
    _no_token(result)


def test_a_refused_token_does_not_change_the_exit_code(
    shop: Path, quality_service: FakeQuality, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QA_QUALITY_URL", quality_service.url)
    monkeypatch.setenv("QA_QUALITY_TOKEN", "dqu_" + "x" * 43)

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert "not uploaded: DI Quality refused the token (HTTP 401: the upload token is" in (
        result.stderr
    )
    assert quality_service.runs == {}


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (413, "larger than DI Quality takes (HTTP 413"),
        (422, "DI Quality refused the run (HTTP 422: refused)"),
        (429, "DI Quality asks to wait (HTTP 429); upload it in 60 s"),
    ],
)
def test_other_refusals_are_reported(
    shop: Path, configured: FakeQuality, answer: int, message: str
) -> None:
    configured.answer = answer

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert message in result.stderr
    _no_token(result)


def test_an_unreachable_service_does_not_change_the_exit_code(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QA_QUALITY_URL", "http://127.0.0.1:9")  # nothing listens there
    monkeypatch.setenv("QA_QUALITY_TOKEN", TOKEN)
    monkeypatch.setattr("qa_execution.quality.BACKOFF_SECONDS", (0.0, 0.0))

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert "did not take the run after 3 attempts: network error" in result.stderr


def test_rerun_uploads_its_execution(shop: Path, configured: FakeQuality) -> None:
    first = _qa("test", "-s", "health.feature", "--no-upload")
    (first_id,) = _execution_ids(first.output)

    result = _qa("rerun", first_id)

    assert result.exit_code == 0, result.output
    (rerun_id,) = _execution_ids(result.output)
    assert list(configured.runs) == [rerun_id] and rerun_id != first_id


def test_execution_upload_sends_a_stored_run_again(shop: Path, configured: FakeQuality) -> None:
    first = _qa("test", "-s", "health.feature")
    (run_id,) = _execution_ids(first.output)
    assert "junit_xml" in configured.runs[run_id]

    result = _qa("execution", "upload", run_id[:15], "--change", "CHG-12")

    assert result.exit_code == 0, result.output
    assert f"uploaded again (replaced) {run_id} (HTTP 200)" in result.output
    assert "junit_xml" not in configured.runs[run_id]  # a stored run has no JUnit XML
    assert configured.runs[run_id]["context"]["change"] == "CHG-12"
    _no_token(result)


def test_execution_upload_fails_without_configuration(shop: Path) -> None:
    first = _qa("test", "-s", "health.feature")
    (run_id,) = _execution_ids(first.output)

    result = _qa("execution", "upload", run_id)

    assert result.exit_code == 1
    assert "Error: not uploaded: DI Quality is not configured" in result.stderr


def test_execution_upload_fails_on_a_refusal(shop: Path, configured: FakeQuality) -> None:
    first = _qa("test", "-s", "health.feature", "--no-upload")
    (run_id,) = _execution_ids(first.output)
    configured.answer = 422

    result = _qa("execution", "upload", run_id)

    assert result.exit_code == 1
    assert "Error: not uploaded: DI Quality refused the run (HTTP 422: refused)" in result.stderr
