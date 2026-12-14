"""`qa scenario draft`: scenario drafts from a story's acceptance criteria (D3, D4)."""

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

READY: dict[str, Any] = {**ANSWER, "item": {**ANSWER["item"], "readiness": "ready"}}
DICTIONARY_AC = {
    "id": "AC-3",
    "format": "gwt",
    "given": ['the user opens "/checkout/failed"'],
    "when": 'the user clicks "role:button=Retry"',
    "then": ['the page shows "Payment sent"'],
    "text": "Given the failed checkout, when the user retries, then the payment is sent.",
}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    assert runner.invoke(app, ["init", str(tmp_path), "--id", "shop"]).exit_code == 0
    return tmp_path


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Server:
    fake = Server(body=READY)
    monkeypatch.setattr(
        main, "fetch_story", functools.partial(fetch_story, transport=fake.transport)
    )
    monkeypatch.setenv("QA_DEFINITION_URL", "https://definition.example.com")
    monkeypatch.setenv("QA_DEFINITION_TOKEN", TOKEN)
    monkeypatch.delenv("QA_DEFINITION_WORKSPACE", raising=False)
    return fake


def draft(project: Path, *args: str, input: str | None = None) -> Any:
    return runner.invoke(
        app,
        ["scenario", "draft", "PAY-125", "--config", str(project / "qa.yaml"), *args],
        input=input,
    )


def feature(project: Path) -> str:
    return (project / "scenarios" / "PAY-125.feature").read_text()


def test_draft_writes_one_scenario_per_criterion(project: Path, server: Server) -> None:
    result = draft(project, "--yes")

    assert result.exit_code == 0, result.output
    assert "Wrote " in result.stdout
    assert "2 scenarios, 0 ready, 2 with steps to write" in result.stdout
    text = feature(project)
    assert text.startswith(
        "# Drafted by `qa scenario draft PAY-125` from DI Definition "
        "(https://demo.atlassian.net/browse/PAY-125).\n"
    )
    assert "  @PAY-125:AC-1 @pos\n  Scenario: PAY-125/AC-1 the payment is sent again\n" in text
    assert "    Given a failed payment\n" in text
    assert "  @PAY-125:AC-2 @pos\n" in text
    assert TOKEN not in result.output

    compiled = runner.invoke(app, ["scenario", "compile", "--config", str(project / "qa.yaml")])
    assert "2 blocked" in compiled.stdout


def test_steps_in_the_dictionary_compile_ready(project: Path, server: Server) -> None:
    source = {**SOURCE, "acScenarios": [DICTIONARY_AC]}
    server.body = json.dumps({**READY, "source": source}).encode()

    result = draft(project, "--yes")

    assert result.exit_code == 0, result.output
    assert "1 scenario, 1 ready, 0 with steps to write" in result.stdout
    assert "TODO" not in feature(project)
    compiled = runner.invoke(app, ["scenario", "compile", "--config", str(project / "qa.yaml")])
    assert compiled.exit_code == 0, compiled.output
    assert "1 ready" in compiled.stdout


def test_a_story_that_is_not_ready_is_refused(project: Path, server: Server) -> None:
    server.body = json.dumps(ANSWER).encode()

    result = draft(project, "--yes")

    assert result.exit_code == 1
    assert "  blocking: Idempotency strategy missing" in result.stderr
    assert "PAY-125 is not ready in DI Definition" in result.stderr
    assert not (project / "scenarios" / "PAY-125.feature").exists()

    forced = draft(project, "--yes", "--force")
    assert forced.exit_code == 0, forced.output
    assert (
        "# Drafted although the story is not ready (--force): Idempotency strategy missing.\n"
        in feature(project)
    )


def test_gate_one_leaves_criteria_out(project: Path, server: Server) -> None:
    result = draft(project, input="y\nmaybe\nl\ny\n")

    assert result.exit_code == 0, result.output
    assert "Answer y, n or l." in result.stdout
    assert "not automated: AC-2" in result.stdout
    text = feature(project)
    assert "# Not automated (later): AC-2: While retrying, the Retry button is disabled\n" in text
    assert "@PAY-125:AC-2" not in text


def test_gate_two_shows_the_steps_to_write_and_may_stop(project: Path, server: Server) -> None:
    result = draft(project, input="y\ny\nn\n")

    assert result.exit_code == 0, result.output
    assert "2 scenarios with steps to write (TODO):" in result.stdout
    assert "    TODO Given a failed payment\n" in result.stdout
    assert result.stdout.endswith("Nothing written.\n")
    assert not (project / "scenarios" / "PAY-125.feature").exists()


def test_nothing_to_automate(project: Path, server: Server) -> None:
    result = draft(project, input="n\nl\n")

    assert result.exit_code == 0
    assert "Nothing to draft" in result.stdout
    assert not (project / "scenarios" / "PAY-125.feature").exists()


def test_an_existing_file_is_synchronised_not_replaced(project: Path, server: Server) -> None:
    assert draft(project, "--yes").exit_code == 0
    again = draft(project, "--yes")
    assert again.exit_code == 0
    assert "is in step with PAY-125; nothing to change" in again.stdout

    path = project / "scenarios" / "PAY-125.feature"
    path.write_text(
        feature(project).replace("    Given a failed payment\n", '    Given the user opens "/"\n')
    )
    edited = path.read_text()

    synced = draft(project, "--yes")
    assert synced.exit_code == 0, synced.output
    assert "is in step with PAY-125" in synced.stdout
    assert path.read_text() == edited  # a step written by hand stays

    replaced = draft(project, "--yes", "--overwrite")
    assert replaced.exit_code == 0, replaced.output
    assert '-    Given the user opens "/"\n+    Given a failed payment\n' in replaced.stdout
    assert "Given a failed payment" in path.read_text()


def changed_story(server: Server, *criteria: dict[str, Any]) -> None:
    server.body = json.dumps(
        {**READY, "source": {**SOURCE, "acScenarios": list(criteria)}}
    ).encode()


def test_sync_reviews_a_changed_criterion_and_obsoletes_a_removed_one(
    project: Path, server: Server
) -> None:
    assert draft(project, "--yes").exit_code == 0
    first = SOURCE["acScenarios"][0]
    changed_story(
        server,
        {
            **first,
            "text": "Given a failed payment, when the user taps Retry once, "
            "then the payment is sent again.",
        },
    )

    result = draft(project, input="y\ny\ny\n")

    assert result.exit_code == 0, result.output
    assert "review    AC-1" in result.stdout
    assert "obsolete  AC-2" in result.stdout
    assert "Wrote " in result.stdout and "2 changes" in result.stdout
    assert "Next: check the steps of the scenarios marked REVIEW" in result.stdout
    text = feature(project)
    assert "  # REVIEW (" in text
    assert "it said: Given a failed payment," in text
    assert "@PAY-125:AC-2 @pos @obsolete" in text

    deleted = draft(project, "--yes")
    assert deleted.exit_code == 0, deleted.output
    assert "delete    AC-2" in deleted.stdout
    assert "@PAY-125:AC-2" not in feature(project)
    assert "# REVIEW (" in feature(project)  # only a person deletes it


def test_sync_asks_gate_one_for_a_new_criterion(project: Path, server: Server) -> None:
    assert draft(project, "--yes").exit_code == 0
    changed_story(server, *SOURCE["acScenarios"], DICTIONARY_AC)

    result = draft(project, input="y\ny\n")

    assert result.exit_code == 0, result.output
    assert "add       AC-3" in result.stdout
    assert "Automate AC-3?" in result.stdout
    text = feature(project)
    assert "  @PAY-125:AC-3 @pos\n" in text
    assert '    Then the page shows "Payment sent"\n' in text


def test_sync_changes_only_what_is_accepted(project: Path, server: Server) -> None:
    assert draft(project, "--yes").exit_code == 0
    before = feature(project)
    changed_story(server, SOURCE["acScenarios"][0])

    declined = draft(project, input="n\n")
    assert declined.exit_code == 0, declined.output
    assert "Nothing written: no change was accepted." in declined.stdout
    assert feature(project) == before

    stopped = draft(project, input="y\nn\n")
    assert stopped.exit_code == 0, stopped.output
    assert stopped.stdout.endswith("Nothing written.\n")
    assert feature(project) == before


def test_output_and_a_saved_answer(project: Path, tmp_path: Path) -> None:
    answer = tmp_path / "pay-125.json"
    answer.write_text(json.dumps(READY))
    out = tmp_path / "elsewhere" / "retry.feature"

    result = draft(project, "--file", str(answer), "--output", str(out), "--yes")

    assert result.exit_code == 0, result.output
    assert out.read_text().startswith(
        "# Drafted by `qa scenario draft PAY-125` from the file pay-125.json.\n"
    )


def test_a_story_without_numbered_criteria(project: Path, server: Server) -> None:
    source = {key: value for key, value in SOURCE.items() if key != "acScenarios"}
    server.body = json.dumps({**READY, "source": source}).encode()

    result = draft(project, "--yes")

    assert result.exit_code == 1
    assert "Warning: 2 acceptance criteria without AC-n ids cannot be drafted" in result.stderr
    assert "has no acceptance criteria with AC-n ids to draft" in result.stderr
