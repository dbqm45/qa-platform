"""`qa test` / `qa rerun` / `qa execution publish` send tests.completed to pdi.

A local receiver on 127.0.0.1 checks every request as pdi does (path, headers,
signature) and the event against the pinned contract.
"""

import hashlib
import hmac
import json
import re
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from qa_cli.main import app
from qa_execution.pdi import validate_event
from tests.integration import test_cli_json_summary as api_cli
from tests.unit.test_suite_login import SUB

runner = CliRunner()


def _plain(text: str) -> str:
    """Typer's usage error as one line, without the colours, box and wrapping of a CI terminal."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    return " ".join(re.sub(r"[│╭╮╰╯─]", " ", text).split())


SECRET = "pdi-signing-secret-for-tests"

HEALTH = """\
Feature: Health
  Scenario: Health
    When the client sends GET "/health"
    Then the response field "status" is "ok"
"""


def pdi_verify_signature(
    secret: str, timestamp: str | None, body: bytes, signature: str | None
) -> None:
    """pdi's ``verify_signature`` (pdi/src/pdi/inbox.py), re-implemented for the test."""
    if not timestamp or not timestamp.isdigit():
        raise ValueError("no timestamp")
    if abs(time.time() - int(timestamp)) > 300:
        raise ValueError("stale timestamp")
    if not signature or not signature.startswith("v1="):
        raise ValueError("no v1 signature")
    expected = hmac.new(
        secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(signature[3:].encode(), expected.encode()):
        raise ValueError("signature does not match")


@dataclass
class FakePdi:
    url: str
    answer: int = 202
    events: list[dict[str, Any]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@pytest.fixture
def pdi_receiver() -> Iterator[FakePdi]:
    fake = FakePdi(url="")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["content-length"]))
            try:
                assert self.path == "/events/di-quality", self.path
                assert self.headers["content-type"] == "application/json"
                assert self.headers["x-pdi-event"] == "tests.completed"
                pdi_verify_signature(
                    SECRET,
                    self.headers["x-pdi-timestamp"],
                    body,
                    self.headers["x-pdi-signature"],
                )
                event = json.loads(body)
                validate_event(event)
                fake.events.append(event)
            except Exception as error:
                fake.problems.append(repr(error))
            status = fake.answer if not fake.problems else 401
            data = json.dumps({"error": "refused"} if status >= 400 else {}).encode()
            self.send_response(status)
            self.send_header("content-length", str(len(data)))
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
def project(api_project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The API project with the tested application's repository in qa.yaml."""
    checkout = api_project / "shop"
    checkout.mkdir()
    git = ["git", "-C", str(checkout), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "app"], check=True)
    args = ["project", "repo", "add", "shop", "--path", "shop"]
    assert runner.invoke(app, [*args, "--url", "https://github.com/acme/shop"]).exit_code == 0
    (api_project / "scenarios" / "health.feature").write_text(HEALTH)
    for name in ("QA_PDI_EVENTS_URL", "QA_PDI_SIGNING_SECRET", "QA_REPORT_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    return api_project


api_project = api_cli.project  # the Example Shop API project of the JSON summary tests


@pytest.fixture
def configured(pdi_receiver: FakePdi, monkeypatch: pytest.MonkeyPatch) -> FakePdi:
    monkeypatch.setenv("QA_PDI_EVENTS_URL", pdi_receiver.url)
    monkeypatch.setenv("QA_PDI_SIGNING_SECRET", SECRET)
    return pdi_receiver


def _head(project: Path) -> str:
    out = subprocess.run(
        ["git", "-C", str(project / "shop"), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    return out.stdout.strip()


def _qa(*args: str) -> Result:
    return runner.invoke(app, list(args))


def _execution_ids(output: str) -> list[str]:
    return [line.split()[1].rstrip(":") for line in output.splitlines() if "  execution " in line]


def test_every_execution_is_sent_after_qa_test(project: Path, configured: FakePdi) -> None:
    result = _qa("test", "-s", "orders.feature", "--change", "CHG-12", "--item", "TSK-57")

    assert result.exit_code == 1, result.output  # a test failed; sending does not change it
    assert configured.problems == []
    by_id = {e["payload"]["execution_id"]: e for e in configured.events}
    assert sorted(by_id) == sorted(_execution_ids(result.output))
    outcomes = sorted(e["payload"]["outcome"] for e in configured.events)
    assert outcomes == ["failed", "passed"]  # the unresolvable scenario never ran
    payload = configured.events[0]["payload"]
    assert payload["subject"] == {
        "repo": "acme/shop",
        "commit": _head(project),
        "environment": "app",
    }
    assert payload["change"] == "CHG-12" and payload["items"] == ["TSK-57"]
    assert payload["scope"] == "be"
    assert payload["fingerprint"].startswith("sha256:")
    failed = next(e for e in configured.events if e["payload"]["outcome"] == "failed")
    assert failed["payload"]["failures"][0]["test"] == "orders.wrong-total"
    assert "bob-password" not in json.dumps(configured.events)  # masked like in the report
    assert result.output.count("pdi: sent tests.completed for ") == 2
    assert SECRET not in result.output


def test_nothing_is_sent_when_pdi_is_not_configured(project: Path, pdi_receiver: FakePdi) -> None:
    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert pdi_receiver.events == [] and "pdi" not in result.output


def test_no_publish(project: Path, configured: FakePdi) -> None:
    result = _qa("test", "-s", "health.feature", "--no-publish")

    assert result.exit_code == 0, result.output
    assert configured.events == [] and "pdi" not in result.output


def test_publish_without_configuration_is_reported(project: Path) -> None:
    result = _qa("test", "-s", "health.feature", "--publish")

    assert result.exit_code == 0
    assert "pdi: not sent: set QA_PDI_EVENTS_URL and QA_PDI_SIGNING_SECRET" in result.stderr


def test_refused_event_does_not_change_the_exit_code(project: Path, configured: FakePdi) -> None:
    configured.answer = 400

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    (execution_id,) = _execution_ids(result.output)
    assert (
        f"pdi: {execution_id} not sent: pdi refused the event: HTTP 400 "
        '({"error": "refused"})' in result.stderr
    )
    assert len(configured.events) == 1  # sent once, not retried


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"QA_PDI_EVENTS_URL": "http://pdi.example.com"}, "QA_PDI_EVENTS_URL must use https://"),
        ({"QA_PDI_SIGNING_SECRET": SECRET}, "QA_PDI_SIGNING_SECRET is set but QA_PDI_EVENTS_URL"),
    ],
)
def test_bad_configuration_is_reported(
    project: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str], message: str
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("QA_PDI_SIGNING_SECRET", SECRET)

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0
    assert f"pdi: not sent: {message}" in result.stderr
    assert SECRET not in result.output


def test_bad_options_are_refused_before_running(project: Path, configured: FakePdi) -> None:
    result = _qa("test", "-s", "health.feature", "--change", "chg-1")

    assert result.exit_code == 2
    assert "--change must be a key like CHG-12" in _plain(result.output)
    assert "Ran " not in result.output and configured.events == []


def test_rerun_is_sent_too(project: Path, configured: FakePdi) -> None:
    first = _execution_ids(_qa("test", "-s", "health.feature", "--no-publish").output)[0]

    result = _qa("rerun", first, "--app-version", "1.4.0")

    assert result.exit_code == 0, result.output
    (event,) = configured.events
    assert event["payload"]["subject"]["version"] == "1.4.0"
    assert event["payload"]["execution_id"] != first


def test_execution_publish(
    project: Path, configured: FakePdi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QA_REPORT_BASE_URL", "https://qa.example.com/executions")
    (execution_id,) = _execution_ids(_qa("test", "-s", "health.feature", "--no-publish").output)

    result = _qa("execution", "publish", execution_id[:-1], "--repo", "acme/shop-fork")

    assert result.exit_code == 0, result.output
    assert result.output.startswith(
        f"sent tests.completed for {execution_id} (passed, acme/shop-fork@"
    )
    (event,) = configured.events
    assert event["payload"]["report_url"] == (
        f"https://qa.example.com/executions/{execution_id}/report.html"
    )
    # repository named on the command line, commit from the only repository in qa.yaml
    assert event["payload"]["subject"]["commit"] == _head(project)

    configured.answer = 400
    result = _qa("execution", "publish", execution_id)
    assert result.exit_code == 1
    assert "Error: not sent: pdi refused the event: HTTP 400" in result.stderr


def test_execution_publish_needs_configuration(project: Path) -> None:
    (execution_id,) = _execution_ids(_qa("test", "-s", "health.feature").output)

    result = _qa("execution", "publish", execution_id)

    assert result.exit_code == 1
    assert "Error: not sent: pdi is not configured" in result.stderr
    assert _qa("execution", "publish", "nope").exit_code == 1


def test_execution_publish_unknown_repository(project: Path, configured: FakePdi) -> None:
    assert (
        _qa("project", "repo", "add", "web", "--url", "https://github.com/acme/web").exit_code == 0
    )
    (execution_id,) = _execution_ids(_qa("test", "-s", "health.feature").output)

    result = _qa("execution", "publish", execution_id)

    assert result.exit_code == 1
    assert "qa.yaml lists 2 repositories; pass --repo owner/name" in result.stderr
    assert configured.events == []


# --- started_by: the person signed in with qa login (contract 0.35.0) -----------------


@pytest.fixture
def session_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "config" / "qa-platform" / "session.json"
    monkeypatch.setenv("QA_SUITE_SESSION_FILE", str(path))
    return path


def test_qa_test_sends_who_started_it(
    project: Path, configured: FakePdi, suite_identity: Any, session_file: Path
) -> None:
    assert runner.invoke(app, ["login", "--issuer", suite_identity.issuer]).exit_code == 0

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert configured.problems == []
    assert [e["payload"]["started_by"] for e in configured.events] == [
        {"name": "Ola Nowak", "id": SUB, "kind": "human"}
    ]


def test_an_ended_session_does_not_stop_the_result(
    project: Path, configured: FakePdi, suite_identity: Any, session_file: Path
) -> None:
    assert runner.invoke(app, ["login", "--issuer", suite_identity.issuer]).exit_code == 0
    suite_identity.refresh_answer = "invalid_grant"

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert "pdi: note: started_by left out: the sign-in has expired" in result.stderr
    assert len(configured.events) == 1
    assert "started_by" not in configured.events[0]["payload"]


def test_without_a_session_nothing_changes(project: Path, configured: FakePdi) -> None:
    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert "started_by" not in configured.events[0]["payload"]
    assert "note" not in result.output


def test_items_come_from_the_scenario_tags(project: Path, configured: FakePdi) -> None:
    (project / "scenarios" / "health.feature").write_text("@PAY-124:AC-1\n" + HEALTH)

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    (event,) = configured.events
    assert event["payload"]["items"] == ["PAY-124"]
    assert "pdi: note: items from the scenario's tags: PAY-124" in result.stderr
