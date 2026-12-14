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

from tests.integration.test_cli_pdi import (  # noqa: F401
    SECRET,
    FakePdi,
    _execution_ids,
    _head,
    _qa,
    api_project,
    pdi_receiver,
    project,
)

TOKEN = "dqu_" + "q" * 43


@dataclass
class FakeQuality:
    url: str
    answer: int | None = None
    """A fixed answer; by default 201 for a new run and 200 for one sent again."""
    runs: dict[str, dict[str, Any]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    public: str | None = None
    """The address the run pages are answered under, as PUBLIC_URL; by default the service's own."""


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
                        answer = {"url": f"{fake.public or fake.url}/o/acme/p/shop/e/{run_id}"}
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


# --- With pdi: the run's page is the event's report_url ---------------------


@pytest.fixture
def both(
    configured: FakeQuality,
    pdi_receiver: FakePdi,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[FakeQuality, FakePdi]:
    monkeypatch.setenv("QA_PDI_EVENTS_URL", pdi_receiver.url)
    monkeypatch.setenv("QA_PDI_SIGNING_SECRET", SECRET)
    return configured, pdi_receiver


def _report_urls(pdi: FakePdi) -> dict[str, str | None]:
    return {e["payload"]["execution_id"]: e["payload"].get("report_url") for e in pdi.events}


def test_the_run_page_is_the_report_url(both: tuple[FakeQuality, FakePdi]) -> None:
    quality, pdi = both
    quality.public = "https://quality.example.test"
    result = _qa("test", "-s", "orders.feature")

    assert result.exit_code == 1, result.output
    assert quality.problems == [] and pdi.problems == []
    ids = _execution_ids(result.output)
    assert _report_urls(pdi) == {
        i: f"https://quality.example.test/o/acme/p/shop/e/{i}" for i in ids
    }
    for i in ids:  # uploaded first, so the event can name the page
        assert result.output.index(f"quality: uploaded {i}") < result.output.index(
            f"pdi: sent tests.completed for {i}"
        )
    _no_token(result)


def test_a_local_http_page_is_not_sent_but_noted(both: tuple[FakeQuality, FakePdi]) -> None:
    quality, pdi = both
    result = _qa("test", "-s", "orders.feature")

    assert result.exit_code == 1, result.output
    assert pdi.problems == [] and len(pdi.events) == 2
    assert set(_report_urls(pdi).values()) == {None}
    assert result.stderr.count(f"pdi: note: report_url: DI Quality's address {quality.url}/") == 2
    assert "only an https address" in result.stderr


def test_the_base_url_is_the_fallback(
    both: tuple[FakeQuality, FakePdi], monkeypatch: pytest.MonkeyPatch
) -> None:
    quality, pdi = both
    monkeypatch.setenv("QA_REPORT_BASE_URL", "https://reports.example.test/qa/")
    quality.answer = 401  # not uploaded: the run has no page
    result = _qa("test", "-s", "orders.feature")

    assert result.exit_code == 1, result.output
    assert result.stderr.count("quality: ") == 2 and "not uploaded" in result.stderr
    ids = _execution_ids(result.output)
    assert _report_urls(pdi) == {i: f"https://reports.example.test/qa/{i}/report.html" for i in ids}
    assert "report_url:" not in result.stderr


def test_without_an_upload_nor_a_base_url_the_event_has_no_report_url(
    both: tuple[FakeQuality, FakePdi],
) -> None:
    quality, pdi = both
    quality.answer = 401
    result = _qa("test", "-s", "orders.feature")

    assert result.exit_code == 1, result.output
    assert len(pdi.events) == 2 and set(_report_urls(pdi).values()) == {None}
