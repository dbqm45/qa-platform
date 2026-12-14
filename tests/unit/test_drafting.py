"""Scenario drafts from acceptance criteria, without an LLM (D3, docs/plan-scenario-draft.pl.md)."""

from pathlib import PurePosixPath
from typing import Any

from qa_core.scenarios.drafting import (
    TODO_COMMENT,
    Automate,
    check_draft,
    draft_scenario,
    render_feature,
)
from qa_execution.builtin import builtin_registry
from qa_schemas.enums import CompilationStatus
from qa_schemas.story import Story

REGISTRY = builtin_registry()
PATH = PurePosixPath("scenarios/PAY-125.feature")
BASE = PurePosixPath("scenarios")


def story(*criteria: dict[str, Any], **fields: Any) -> Story:
    return Story.model_validate(
        {"key": "PAY-125", "title": "Retry payment", "criteria": list(criteria), **fields}
    )


GWT = {
    "id": "AC-1",
    "format": "gwt",
    "given": ["the user opens “/checkout/failed”"],
    "when": 'The user clicks "role:button=Retry"',
    "then": ['the page shows "Payment sent".', "the payment is sent again"],
    "text": "Given a failed payment, when the user taps Retry, then the payment is sent again.",
}
FREE = {"id": "AC-2", "format": "free", "text": "While retrying,\nthe Retry button is disabled"}


def test_sentences_in_the_dictionary_become_ready_steps() -> None:
    s = story(GWT)
    draft = draft_scenario(s, s.criteria[0], REGISTRY)

    assert [(step.keyword, step.text, step.ready) for step in draft.steps] == [
        ("Given", 'the user opens "/checkout/failed"', True),
        ("When", 'the user clicks "role:button=Retry"', True),
        ("Then", 'the page shows "Payment sent"', True),
        ("And", "the payment is sent again", False),
    ]
    assert draft.todo == 1
    assert draft.name == 'PAY-125/AC-1 the page shows "Payment sent"'


def test_a_criterion_without_a_result_gets_one_placeholder() -> None:
    s = story(FREE)
    draft = draft_scenario(s, s.criteria[0], REGISTRY)

    assert [(step.keyword, step.text) for step in draft.steps] == [
        ("Then", "TODO: the steps of AC-2")
    ]
    assert draft.name == "PAY-125/AC-2 While retrying, the Retry button is disabled"


def test_a_long_name_is_cut_at_a_word() -> None:
    s = story({**FREE, "text": "word " * 40})
    name = draft_scenario(s, s.criteria[0], REGISTRY).name

    assert len(name) <= 80
    assert name.endswith("word…")


def test_the_file_traces_every_criterion() -> None:
    s = story(GWT, FREE, {**FREE, "id": "AC-3", "text": "It looks like the suite"})
    drafts = [draft_scenario(s, c, REGISTRY) for c in s.criteria[:2]]
    text = render_feature(s, drafts, {"AC-3": Automate.NO}, origin="DI Definition")

    assert text.startswith(
        "# Drafted by `qa scenario draft PAY-125` from DI Definition.\n"
        "# Steps under a TODO comment are not qa steps yet: their scenarios compile as blocked.\n"
        "# Not automated (no): AC-3: It looks like the suite\n"
        "@PAY-125\n"
        "Feature: PAY-125 Retry payment\n"
    )
    assert (
        "  # AC-2: While retrying, the Retry button is disabled\n"
        "  @PAY-125:AC-2 @pos\n"
        "  Scenario: PAY-125/AC-2 While retrying, the Retry button is disabled\n"
        f"    {TODO_COMMENT}\n"
        "    Then TODO: the steps of AC-2\n"
    ) in text

    check = check_draft(s, text, ["AC-1", "AC-2"], REGISTRY, path=PATH, base=BASE)
    assert check.ok, check.problems
    assert {c.status for c in check.report.specifications} == {CompilationStatus.BLOCKED}


def test_a_ready_draft_compiles_ready() -> None:
    criterion = {**GWT, "then": ['the page shows "Payment sent"']}
    s = story(criterion)
    text = render_feature(s, [draft_scenario(s, s.criteria[0], REGISTRY)], {}, origin="x")

    check = check_draft(s, text, ["AC-1"], REGISTRY, path=PATH, base=BASE)
    assert check.ok
    assert [c.status for c in check.report.specifications] == [CompilationStatus.READY]
    assert "TODO" not in text


def test_story_text_never_adds_a_line() -> None:
    s = story(
        {**FREE, "text": "first\n  Scenario: injected\n    Given x"},
        title="Retry\n@OTHER-1\nFeature: injected",
        blocking=["one\ntwo"],
        readiness="not_ready",
    )
    text = render_feature(
        s, [draft_scenario(s, s.criteria[0], REGISTRY)], {}, origin="the\nfile", forced=True
    )

    assert "# Drafted although the story is not ready (--force): one two.\n" in text
    assert "Feature: PAY-125 Retry @OTHER-1 Feature: injected\n" in text
    assert [line for line in text.splitlines() if line.lstrip().startswith("Scenario:")] == [
        "  Scenario: PAY-125/AC-2 first Scenario: injected Given x"
    ]
    check = check_draft(s, text, ["AC-2"], REGISTRY, path=PATH, base=BASE)
    assert check.ok, check.problems


def test_the_checks_catch_a_missing_or_foreign_criterion() -> None:
    s = story(GWT, FREE)
    text = render_feature(s, [draft_scenario(s, s.criteria[0], REGISTRY)], {}, origin="x")
    foreign = text.replace("@PAY-125:AC-1", "@PAY-999:AC-1")

    assert check_draft(s, text, ["AC-1", "AC-2"], REGISTRY, path=PATH, base=BASE).problems == (
        "AC-2 has 0 scenarios, not one",
    )
    assert check_draft(s, foreign, ["AC-1"], REGISTRY, path=PATH, base=BASE).problems == (
        "scenario 'PAY-125/AC-1 the page shows \"Payment sent\"' names another story (PAY-999)",
        "AC-1 has 0 scenarios, not one",
    )
    assert not check_draft(s, "Feature without colon", [], REGISTRY, path=PATH, base=BASE).ok


def test_an_ears_criterion_uses_its_state_trigger_and_result() -> None:
    s = story(
        {
            "id": "AC-4",
            "format": "ears",
            "given": ["the payment is being retried"],
            "when": "the user opens the checkout",
            "then": ["the Retry button is disabled"],
            "text": "While the payment is being retried, when the user opens the checkout, "
            "the Retry button shall be disabled.",
        }
    )
    draft = draft_scenario(s, s.criteria[0], REGISTRY)

    assert [(step.keyword, step.text) for step in draft.steps] == [
        ("Given", "the payment is being retried"),
        ("When", "the user opens the checkout"),
        ("Then", "the Retry button is disabled"),
    ]
