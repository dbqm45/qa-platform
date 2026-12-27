"""`qa scenario draft`: scenario drafts from a story's acceptance criteria (D3, D4)."""

import functools
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from qa_cli import main
from qa_cli.main import app
from qa_core.scenarios.assisting import AssistError
from qa_execution.assist import AssistAnswer
from qa_execution.definition import fetch_story
from qa_execution.model_gateway import GatewayLink, organization_model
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
    for name in ("QA_QUALITY_URL", "QA_QUALITY_TOKEN", "QA_QUALITY_ORG", "QA_ASSIST_MODEL"):
        monkeypatch.delenv(name, raising=False)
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


ASSIST_CASE = {
    "criterion": "AC-2",
    "kind": "neg",
    "name": "Retry is disabled while a retry runs",
    "quote": "the Retry button is disabled",
    "steps": [
        {"keyword": "Given", "text": 'the user opens "/checkout/failed"'},
        {"keyword": "When", "text": 'the user clicks "role:button=Retry"'},
        {"keyword": "Then", "text": '"role:button=Retry" is disabled'},
    ],
}


def fake_model(
    monkeypatch: pytest.MonkeyPatch, *cases: dict[str, Any], answer: str | None = None
) -> list[str]:
    sent: list[str] = []

    def request_proposals(request: Any, *, model: str) -> str:
        sent.append(request.user)
        return answer if answer is not None else json.dumps({"proposals": list(cases)})

    monkeypatch.setattr(main, "request_proposals", request_proposals)
    return sent


def test_assist_adds_the_cases_that_hold(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    invented = {**ASSIST_CASE, "name": "Invented", "quote": "the button turns grey"}
    sent = fake_model(monkeypatch, ASSIST_CASE, invented)

    result = draft(project, "--assist", "--yes")

    assert result.exit_code == 0, result.output
    assert "(the criteria are sent to Anthropic)" in result.stdout
    assert "rejected  PAY-125/AC-2 Invented: its quote is not in AC-2's text" in result.stdout
    assert "neg   PAY-125/AC-2 Retry is disabled while a retry runs  (3 ready)" in result.stdout
    assert "3 scenarios, 1 ready, 2 with steps to write" in result.stdout
    assert json.loads(sent[0])["story"]["key"] == "PAY-125"
    text = feature(project)
    assert (
        '  # Proposed by --assist from: "the Retry button is disabled"\n'
        "  @PAY-125:AC-2 @neg\n"
        "  Scenario: PAY-125/AC-2 Retry is disabled while a retry runs\n"
    ) in text
    compiled = runner.invoke(app, ["scenario", "compile", "--config", str(project / "qa.yaml")])
    assert "1 ready" in compiled.stdout and "2 blocked" in compiled.stdout

    # synchronising keeps the case: it carries its criterion's comment
    assert "is in step with PAY-125" in draft(project, "--yes").stdout


def test_assist_asks_for_each_case(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_model(monkeypatch, ASSIST_CASE)

    result = draft(project, "--assist", input="y\ny\nn\ny\n")

    assert result.exit_code == 0, result.output
    assert "Keep PAY-125/AC-2 Retry is disabled while a retry runs?" in result.stdout
    assert "@neg" not in feature(project)


def test_assist_errors_write_nothing(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_model(monkeypatch, answer="Sure! Here are a few cases.")

    result = draft(project, "--assist", "--yes")

    assert result.exit_code == 1
    assert "Error: --assist: the answer is not JSON" in result.stderr
    assert not (project / "scenarios" / "PAY-125.feature").exists()


def test_assist_without_the_sdk(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "anthropic", None)

    result = draft(project, "--assist", "--yes")

    assert result.exit_code == 1
    assert "--assist needs the Anthropic SDK; install it with the assist extra" in result.stderr


def test_assist_options_are_refused_where_they_do_not_apply(
    project: Path, server: Server, tmp_path: Path
) -> None:
    pages = tmp_path / "pages.yaml"
    pages.write_text("/checkout/failed: Retry button\n")
    alone = draft(project, "--pages", str(pages), "--yes")
    assert alone.exit_code == 1
    assert "--pages goes with --assist" in alone.stderr

    assert draft(project, "--yes").exit_code == 0
    existing = draft(project, "--assist", "--yes")
    assert existing.exit_code == 1
    assert "--assist drafts a new file" in existing.stderr


# --- The organization's model gateway (AN14) -----------------------------------

QUALITY_TOKEN = "dqu_" + "B" * 43


def quality_answers(monkeypatch: pytest.MonkeyPatch, answer: httpx.Response) -> list[httpx.Request]:
    """DI Quality's GET /api/v1/model answering ``answer``; the requests it got."""
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer

    monkeypatch.setattr(
        main,
        "organization_model",
        functools.partial(organization_model, transport=httpx.MockTransport(handle)),
    )
    monkeypatch.setenv("QA_QUALITY_URL", "https://quality.example.com")
    monkeypatch.setenv("QA_QUALITY_TOKEN", QUALITY_TOKEN)
    return seen


def fake_gateway(monkeypatch: pytest.MonkeyPatch, *cases: dict[str, Any]) -> list[tuple[str, str]]:
    asked: list[tuple[str, str]] = []

    def request_gateway_answer(request: Any, link: GatewayLink, *, model: str) -> AssistAnswer:
        asked.append((link.host, model))
        return AssistAnswer(json.dumps({"proposals": list(cases)}), model, 1, 1)

    monkeypatch.setattr(main, "request_gateway_answer", request_gateway_answer)
    return asked


GATEWAY_ANSWER = {
    "connection": {
        "organization": "acme",
        "base_url": "https://gateway.acme.example",
        "auth": "suite_token",
        "protocol": "openai",
        "default_model": "org-default",
        "fast_model": None,
        "updated_at": "2026-12-18T10:00:00Z",
        "updated_by": "Ada",
    },
    "gateway_token": {"access_token": "suite-gateway-token", "expires_in": 280},
}


def test_assist_asks_the_organizations_gateway(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = quality_answers(monkeypatch, httpx.Response(200, json=GATEWAY_ANSWER))
    direct = fake_model(monkeypatch, ASSIST_CASE)
    asked = fake_gateway(monkeypatch, ASSIST_CASE)

    result = draft(project, "--assist", "--yes")

    assert result.exit_code == 0, result.output
    assert asked == [("gateway.acme.example", "org-default")]
    assert direct == []
    assert "through acme's model gateway" in result.stdout
    assert "(the criteria are sent to gateway.acme.example)" in result.stdout
    assert "suite-gateway-token" not in result.output
    assert seen[0].headers["authorization"] == f"Bearer {QUALITY_TOKEN}"
    assert "@neg" in feature(project)


def test_assist_model_can_still_be_named_with_a_gateway(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    quality_answers(monkeypatch, httpx.Response(200, json=GATEWAY_ANSWER))
    asked = fake_gateway(monkeypatch)
    monkeypatch.setenv("QA_ASSIST_MODEL", "org-other")

    assert draft(project, "--assist", "--yes").exit_code == 0
    assert asked == [("gateway.acme.example", "org-other")]


def test_assist_without_a_gateway_asks_anthropic(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    none = {"error": "the organization has no model connection", "organization": "acme"}
    quality_answers(monkeypatch, httpx.Response(404, json=none))
    sent = fake_model(monkeypatch, ASSIST_CASE)

    result = draft(project, "--assist", "--yes")

    assert result.exit_code == 0, result.output
    assert "The organization has no model gateway; --assist asks Anthropic directly." in (
        result.stdout
    )
    assert "(the criteria are sent to Anthropic)" in result.stdout
    assert len(sent) == 1


def test_assist_stops_when_the_organizations_choice_cannot_be_read(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    quality_answers(monkeypatch, httpx.Response(503, json={"error": "identity is down"}))
    sent = fake_model(monkeypatch, ASSIST_CASE)

    result = draft(project, "--assist", "--yes")

    assert result.exit_code == 1
    assert "cannot read the organization's model (HTTP 503: identity is down)" in result.stderr
    assert sent == []
    assert not (project / "scenarios" / "PAY-125.feature").exists()


def test_assist_needs_a_sign_in_when_quality_is_set(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = quality_answers(monkeypatch, httpx.Response(200, json=GATEWAY_ANSWER))
    monkeypatch.delenv("QA_QUALITY_TOKEN")
    monkeypatch.setattr(main, "_sign_in", lambda note=True: (None, "not signed in"))
    sent = fake_model(monkeypatch, ASSIST_CASE)

    result = draft(project, "--assist", "--yes")

    assert result.exit_code == 1
    assert "QA_QUALITY_URL is set, so the organization's model is asked of DI Quality" in (
        result.stderr
    )
    assert seen == [] and sent == []


# --- Without --assist: the organization's gateway by default (plan-assist-default.pl.md) ---

ASKED_AND_KEPT = "y\ny\ny\ny\n"  # gate 1 for AC-1 and AC-2, keep the case, gate 2


def test_by_default_a_new_draft_asks_the_organizations_gateway(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    quality_answers(monkeypatch, httpx.Response(200, json=GATEWAY_ANSWER))
    direct = fake_model(monkeypatch, ASSIST_CASE)
    asked = fake_gateway(monkeypatch, ASSIST_CASE)

    result = draft(project, input=ASKED_AND_KEPT)

    assert result.exit_code == 0, result.output
    assert asked == [("gateway.acme.example", "org-default")]
    assert direct == []
    assert "through acme's model gateway" in result.stdout
    assert "(on with your organization's gateway; --no-assist skips it)" in result.stdout
    assert "Keep PAY-125/AC-2 Retry is disabled while a retry runs?" in result.stdout
    assert "@neg" in feature(project)


def test_without_a_gateway_the_default_asks_nothing(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without QA_QUALITY_URL, or with an organization that has no gateway, as before."""
    direct = fake_model(monkeypatch, ASSIST_CASE)
    alone = draft(project, input="y\ny\ny\n")
    assert alone.exit_code == 0, alone.output
    assert "Asking " not in alone.stdout and "model gateway" not in alone.output

    none = {"error": "the organization has no model connection", "organization": "acme"}
    seen = quality_answers(monkeypatch, httpx.Response(404, json=none))
    again = draft(project, "--overwrite", input="y\ny\ny\n")
    assert again.exit_code == 0, again.output
    assert len(seen) == 1
    assert "Anthropic" not in again.output and "Asking " not in again.stdout
    assert direct == []
    assert "@neg" not in feature(project)


def test_the_default_skips_what_it_cannot_ask_and_still_drafts(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    quality_answers(monkeypatch, httpx.Response(503, json={"error": "identity is down"}))
    direct = fake_model(monkeypatch, ASSIST_CASE)

    result = draft(project, input="y\ny\ny\n")

    assert result.exit_code == 0, result.output
    assert "--assist skipped: DI Quality cannot read the organization's model" in result.stderr
    assert "drafting the positive scenarios only" in result.stderr
    assert direct == []
    assert "@neg" not in feature(project)


def test_the_default_skips_without_a_sign_in(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = quality_answers(monkeypatch, httpx.Response(200, json=GATEWAY_ANSWER))
    monkeypatch.delenv("QA_QUALITY_TOKEN")
    monkeypatch.setattr(main, "_sign_in", lambda note=True: (None, "not signed in"))

    result = draft(project, input="y\ny\ny\n")

    assert result.exit_code == 0, result.output
    assert "--assist skipped: QA_QUALITY_URL is set" in result.stderr
    assert seen == []
    assert (project / "scenarios" / "PAY-125.feature").exists()


def test_the_default_skips_a_gateway_that_fails(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    quality_answers(monkeypatch, httpx.Response(200, json=GATEWAY_ANSWER))

    def failing(request: Any, link: GatewayLink, *, model: str) -> AssistAnswer:
        raise AssistError("the gateway answered HTTP 502")

    monkeypatch.setattr(main, "request_gateway_answer", failing)

    result = draft(project, input="y\ny\ny\n")

    assert result.exit_code == 0, result.output
    assert "--assist skipped: the gateway answered HTTP 502" in result.stderr
    assert "@neg" not in feature(project)


def test_the_default_is_off_with_yes_no_assist_assist_off_and_a_sync(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = quality_answers(monkeypatch, httpx.Response(200, json=GATEWAY_ANSWER))
    asked = fake_gateway(monkeypatch, ASSIST_CASE)

    assert draft(project, "--yes").exit_code == 0  # no person to review the cases
    assert draft(project, input="y\n").exit_code == 0  # the file exists: a sync
    assert draft(project, "--overwrite", "--no-assist", "--yes").exit_code == 0
    assert draft(project, "--overwrite", "--no-assist", input="y\ny\ny\n").exit_code == 0
    config = project / "qa.yaml"
    config.write_text(config.read_text().replace("project:\n", "project:\n  assist: off\n"))
    assert draft(project, "--overwrite", input="y\ny\ny\n").exit_code == 0

    assert seen == [] and asked == []
    assert "@neg" not in feature(project)
