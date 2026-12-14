"""Synchronising a drafted file with a changed story (D4, docs/plan-scenario-draft.pl.md)."""

from pathlib import PurePosixPath
from typing import Any

from qa_core.scenarios.drafting import Automate, check_draft, draft_scenario, render_feature
from qa_core.scenarios.syncing import Decision, SyncPlan, apply_sync, plan_sync
from qa_execution.builtin import builtin_registry
from qa_schemas.story import Story

REGISTRY = builtin_registry()
TODAY = "2026-12-14"
ONE = "The Retry button sends the payment again"
TWO = "A second failure shows the support number"
THREE = "The receipt names the card used"


def story(*texts: str, ids: tuple[int, ...] | None = None) -> Story:
    numbers = ids or tuple(range(1, len(texts) + 1))
    criteria: list[dict[str, Any]] = [
        {"id": f"AC-{n}", "format": "free", "text": text}
        for n, text in zip(numbers, texts, strict=True)
    ]
    return Story.model_validate({"key": "PAY-125", "title": "Retry payment", "criteria": criteria})


def drafted(s: Story, left_out: dict[str, Automate] | None = None) -> str:
    left_out = left_out or {}
    chosen = [
        draft_scenario(s, criterion, REGISTRY)
        for criterion in s.criteria
        if criterion.id not in left_out
    ]
    return render_feature(s, chosen, left_out, origin="a test")


def decisions(plan: SyncPlan) -> list[tuple[Decision, str, str]]:
    return [(item.decision, item.ac, item.subject) for item in plan.items]


def apply_all(s: Story, text: str, added: dict[str, Automate] | None = None) -> str:
    plan = plan_sync(s, text, today=TODAY)
    answers = {
        ac: (answer, draft_scenario(s, next(c for c in s.criteria if c.id == ac), REGISTRY))
        for ac, answer in (added or {}).items()
    }
    return apply_sync(s, plan, plan.changes, answers)


def assert_valid(s: Story, text: str) -> None:
    check = check_draft(
        s,
        text,
        [],
        REGISTRY,
        path=PurePosixPath("scenarios/PAY-125.feature"),
        base=PurePosixPath("scenarios"),
        exact=False,
    )
    assert check.ok, check.problems


def test_an_unchanged_story_keeps_every_scenario() -> None:
    s = story(ONE, TWO)
    text = drafted(s)
    plan = plan_sync(s, text, today=TODAY)

    assert [d for d, _, _ in decisions(plan)] == [Decision.KEEP, Decision.KEEP]
    assert plan.changes == ()
    assert apply_sync(s, plan, plan.changes, {}) == text


def test_a_changed_criterion_is_marked_for_review_with_its_old_text() -> None:
    before = story(ONE, TWO)
    text = drafted(before)
    after = story(ONE, "A second failure shows the support number and a chat link")

    plan = plan_sync(after, text, today=TODAY)
    assert [(d, ac) for d, ac, _ in decisions(plan)] == [
        (Decision.KEEP, "AC-1"),
        (Decision.REVIEW, "AC-2"),
    ]
    synced = apply_sync(after, plan, plan.changes, {})
    assert "  # AC-2: A second failure shows the support number and a chat link" in synced
    review = f"  # REVIEW ({TODAY}): AC-2 changed in DI Definition; it said: A second failure"
    assert f"{review} shows the\n  #   support number\n" in synced
    assert "@PAY-125:AC-2 @pos" in synced  # steps, tags and name stay
    assert_valid(after, synced)

    # the next sync finds it in step, but still to review until a person deletes the line
    again = plan_sync(after, synced, today=TODAY)
    assert again.changes == ()
    assert any("still to review" in item.detail for item in again.items)


def test_a_removed_criterion_is_tagged_obsolete_then_deleted() -> None:
    before = story(ONE, TWO)
    text = drafted(before)
    after = story(ONE)

    first = plan_sync(after, text, today=TODAY)
    assert [(d, ac) for d, ac, _ in decisions(first)] == [
        (Decision.KEEP, "AC-1"),
        (Decision.OBSOLETE, "AC-2"),
    ]
    marked = apply_sync(after, first, first.changes, {})
    assert "@PAY-125:AC-2 @pos @obsolete" in marked
    assert f"# OBSOLETE ({TODAY}): AC-2 is no longer a criterion of PAY-125" in marked
    assert_valid(after, marked)

    second = plan_sync(after, marked, today=TODAY)
    assert [(d, ac) for d, ac, _ in decisions(second)] == [
        (Decision.KEEP, "AC-1"),
        (Decision.DELETE, "AC-2"),
    ]
    cleaned = apply_sync(after, second, second.changes, {})
    assert cleaned == drafted(after)


def test_a_new_criterion_is_added_after_gate_1() -> None:
    before = story(ONE)
    text = drafted(before)
    after = story(ONE, TWO, THREE)

    plan = plan_sync(after, text, today=TODAY)
    assert [(d, ac) for d, ac, _ in decisions(plan)] == [
        (Decision.KEEP, "AC-1"),
        (Decision.ADD, "AC-2"),
        (Decision.ADD, "AC-3"),
    ]
    synced = apply_all(after, text, {"AC-2": Automate.YES, "AC-3": Automate.LATER})
    assert "  @PAY-125:AC-2 @pos" in synced
    assert "# Not automated (later): AC-3: The receipt names the card used\n@PAY-125\n" in synced
    assert synced.endswith("    Then TODO: the steps of AC-2\n")
    assert_valid(after, synced)

    # nothing more to ask next time: AC-3's note stands for its answer
    assert plan_sync(after, synced, today=TODAY).changes == ()


def test_renumbered_criteria_follow_their_text() -> None:
    before = story(ONE, TWO, THREE)
    text = drafted(before)
    after = story(ONE, THREE)  # AC-2 removed, AC-3 is now AC-2

    plan = plan_sync(after, text, today=TODAY)
    assert [(d, ac) for d, ac, _ in decisions(plan)] == [
        (Decision.KEEP, "AC-1"),
        (Decision.OBSOLETE, "AC-2"),
        (Decision.RENUMBER, "AC-2"),
    ]
    synced = apply_sync(after, plan, plan.changes, {})
    assert "  # AC-2: The receipt names the card used\n  @PAY-125:AC-2 @pos\n" in synced
    assert "  Scenario: PAY-125/AC-2 The receipt names the card used" in synced
    assert "AC-3" not in synced
    assert_valid(after, synced)

    cleaned = apply_all(after, synced)
    assert cleaned == drafted(after)


def test_header_notes_follow_their_criteria() -> None:
    before = story(ONE, TWO, THREE)
    text = drafted(before, {"AC-2": Automate.NO, "AC-3": Automate.LATER})
    after = story(ONE, "The receipt names the card used and its expiry date")

    plan = plan_sync(after, text, today=TODAY)
    assert [(d, ac, subject) for d, ac, subject in decisions(plan)] == [
        (Decision.KEEP, "AC-1", "PAY-125/AC-1 The Retry button sends the payment again"),
        (Decision.REVIEW, "AC-2", "header note"),
        (Decision.DELETE, "AC-3", "header note"),
    ]
    synced = apply_sync(after, plan, plan.changes, {})
    assert (
        "# Not automated (no): AC-2: The receipt names the card used and its expiry date\n"
        "@PAY-125\n"
    ) in synced
    assert "AC-3" not in synced
    assert "Not automated (later)" not in synced


def test_edits_by_hand_and_other_scenarios_stay() -> None:
    before = story(ONE, TWO)
    text = drafted(before).replace(
        "    Then TODO: the steps of AC-1",
        '    Given the user opens "/checkout/failed"\n    Then the page shows "Payment sent"',
    )
    text += (
        "\n  # a negative case written by hand\n"
        "  @PAY-125:AC-1 @neg\n"
        "  Scenario: Retry without a network shows an error\n"
        '    Given the user opens "/checkout/failed"\n'
        '    Then the page shows "Try again"\n'
        "\n  @smoke\n"
        "  Scenario: The checkout page opens\n"
        '    Given the user opens "/checkout"\n'
    )
    after = story(ONE, "A second failure shows the support number and a chat link")

    plan = plan_sync(after, text, today=TODAY)
    assert [(d, ac) for d, ac, _ in decisions(plan)] == [
        (Decision.KEEP, "AC-1"),
        (Decision.REVIEW, "AC-2"),
        (Decision.REVIEW, "AC-1"),  # no `# AC-1:` comment to compare: one review, then in step
    ]
    synced = apply_sync(after, plan, plan.changes, {})
    assert 'Then the page shows "Payment sent"' in synced
    assert "  # a negative case written by hand\n" in synced
    assert "  Scenario: The checkout page opens\n" in synced
    assert "@neg" in synced
    assert_valid(after, synced)
    assert plan_sync(after, synced, today=TODAY).changes == ()


def test_only_accepted_items_change_the_file() -> None:
    before = story(ONE, TWO)
    text = drafted(before)
    after = story(ONE)

    plan = plan_sync(after, text, today=TODAY)
    assert apply_sync(after, plan, [], {}) == text
