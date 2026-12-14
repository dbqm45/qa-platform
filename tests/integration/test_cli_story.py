"""`qa story show`: a story and its acceptance criteria, from DI Definition or a saved answer."""

import functools
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qa_cli import main
from qa_cli.main import app
from qa_execution.definition import fetch_story
from tests.unit.test_definition import ANSWER, SOURCE, TOKEN, Server

runner = CliRunner()


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Server:
    fake = Server()
    fetch = functools.partial(fetch_story, transport=fake.transport)
    monkeypatch.setattr(main, "fetch_story", fetch)
    monkeypatch.setenv("QA_DEFINITION_URL", "https://definition.example.com")
    monkeypatch.setenv("QA_DEFINITION_TOKEN", TOKEN)
    monkeypatch.delenv("QA_DEFINITION_WORKSPACE", raising=False)
    return fake


def test_story_show(server: Server) -> None:
    result = runner.invoke(app, ["story", "show", "PAY-125"])

    assert result.exit_code == 0, result.output
    assert result.stdout == (
        "PAY-125  Retry payment  (story, not ready)\n"
        "https://demo.atlassian.net/browse/PAY-125\n"
        "  blocking: Idempotency strategy missing\n"
        "\n"
        "AC-1  gwt\n"
        "  Given a failed payment\n"
        "  When the user taps Retry\n"
        "  Then the payment is sent again\n"
        "\n"
        "AC-2  free\n"
        "  While retrying, the Retry button is disabled\n"
    )
    assert TOKEN not in result.output


def test_story_show_without_criteria_ids(server: Server) -> None:
    source = {key: value for key, value in SOURCE.items() if key != "acScenarios"}
    server.body = json.dumps({**ANSWER, "source": source}).encode()

    result = runner.invoke(app, ["story", "show", "PAY-125"])

    assert result.exit_code == 0, result.output
    assert "AC-" not in result.stdout
    assert "Warning: 2 acceptance criteria came without AC-n ids" in result.stderr
    assert "  - While retrying, the Retry button is disabled." in result.stderr


def test_story_show_with_no_criteria(server: Server) -> None:
    source: dict[str, Any] = {**SOURCE, "acScenarios": [], "acceptanceCriteria": []}
    server.body = json.dumps({"item": {"readiness": "ready"}, "source": source}).encode()

    result = runner.invoke(app, ["story", "show", "PAY-125"])

    assert result.exit_code == 0, result.output
    assert "(story, ready)" in result.stdout
    assert result.stdout.endswith("\nNo acceptance criteria.\n")


def test_story_show_reports_the_server_problem(server: Server) -> None:
    server.status = 404
    server.body = json.dumps({"detail": "No work item PAY-125"}).encode()

    result = runner.invoke(app, ["story", "show", "PAY-125"])

    assert result.exit_code == 1
    assert result.stderr == "Error: DI Definition answered HTTP 404: No work item PAY-125\n"


def test_story_show_checks_the_key_before_asking(server: Server) -> None:
    result = runner.invoke(app, ["story", "show", "pay-125"])

    assert result.exit_code == 1
    assert "looks like PAY-124" in result.stderr
    assert server.requests == []


def test_story_show_without_an_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("QA_DEFINITION_URL", raising=False)

    result = runner.invoke(app, ["story", "show", "PAY-125"])

    assert result.exit_code == 1
    assert "set QA_DEFINITION_URL" in result.stderr
    assert "--file" in result.stderr


def test_story_show_from_a_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("QA_DEFINITION_URL", raising=False)
    path = tmp_path / "pay125.json"
    path.write_text(json.dumps(SOURCE))

    result = runner.invoke(app, ["story", "show", "PAY-125", "--file", str(path)])

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("PAY-125  Retry payment  (story, readiness unknown)\n")
    assert "AC-2  free" in result.stdout

    wrong = runner.invoke(app, ["story", "show", "PAY-9", "--file", str(path)])
    assert wrong.exit_code == 1
    assert "holds PAY-125, not PAY-9" in wrong.stderr


def test_story_show_never_follows_a_redirect(server: Server) -> None:
    server.status = 302

    result = runner.invoke(app, ["story", "show", "PAY-125"])

    assert result.exit_code == 1
    assert "HTTP 302" in result.stderr
