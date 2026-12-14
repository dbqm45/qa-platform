"""tools/assist_eval.py and evals/assist: the reference set of --assist, graded without the API."""

import importlib.util
import json
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx2
import pytest

from qa_core.scenarios.assisting import AssistError
from qa_execution.assist import AssistAnswer, CutOff

ROOT = Path(__file__).parents[2]


def _tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("assist_eval", ROOT / "tools/assist_eval.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look the module up while the class is built
    spec.loader.exec_module(module)
    return module


ev = _tool()
REFERENCE = ev.load_set()


def quiet(_line: str) -> None:
    pass


def proposal(criterion: str, kind: str, quote: str, name: str = "a case") -> dict[str, Any]:
    return {"criterion": criterion, "kind": kind, "name": name, "quote": quote, "steps": []}


# --- The set -----------------------------------------------------------------------------


def test_the_set_holds_together() -> None:
    assert ev.check_set(REFERENCE) == []


def test_the_set_has_24_stories_8_per_source_and_6_controls() -> None:
    entries = REFERENCE.entries
    assert len(entries) == 24
    for source in ev.SOURCES:
        assert sum(1 for e in entries if e.source == source) == 8
    controls = [e.story.key for e in entries if e.control]
    assert controls == ["SHOP-7", "SHOP-8", "DECK-8", "SHAPE-6", "SHAPE-7", "SHAPE-8"]
    assert sum(len(e.cases) for e in entries) == 45
    # Polish and English, Given/When/Then, EARS and free text
    formats = {c.format for e in entries for c in e.story.criteria}
    assert formats == {"gwt", "ears", "free"}
    assert any("Zakładając" in c.text for e in entries for c in e.story.criteria)


def test_the_pages_maps_go_with_their_applications() -> None:
    for entry in REFERENCE.entries:
        expected = {
            "example-shop": "pages/example-shop.md",
            "sprintdeck": "pages/sprintdeck.md",
            "story-shape": None,
        }[entry.source]
        assert entry.pages_file == expected
        assert (entry.pages is None) == (expected is None)


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    target = tmp_path / "assist"
    shutil.copytree(ROOT / "evals/assist", target)
    return target


def edit_gold(root: Path, change: Callable[[dict[str, Any]], None]) -> None:
    path = root / "gold.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def test_a_quote_that_is_not_in_its_criterion_is_found(copy: Path) -> None:
    def change(data: dict[str, Any]) -> None:
        data["stories"][0]["cases"][0]["quote"] = "words the criterion does not have"

    edit_gold(copy, change)
    problems = ev.check_set(ev.load_set(copy), copy)

    assert "SHOP-1 AC-2 'words the criterion does not have': the quote is not in AC-2's text" in (
        problems
    )
    assert problems[-1] == "gold.md is not up to date: run `tools/assist_eval.py review`"


def test_more_expected_cases_than_assist_keeps_is_found(copy: Path) -> None:
    def change(data: dict[str, Any]) -> None:
        cases = data["stories"][0]["cases"]
        cases += [dict(cases[0]), dict(cases[0])]  # AC-2 had 2

    edit_gold(copy, change)

    assert "SHOP-1 AC-2: 4 expected cases, but --assist keeps at most 3" in ev.check_set(
        ev.load_set(copy), copy
    )


def test_a_story_file_without_an_entry_is_found(copy: Path) -> None:
    shutil.copy(copy / "stories/SHOP-1.json", copy / "stories/SHOP-99.json")

    assert "stories/SHOP-99.json is not in gold.json" in ev.check_set(ev.load_set(copy), copy)


# --- Matching and grading ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "second", "meet"),
    [
        ("below 1", "it orders a quantity below 1 or above 10", True),
        ("Below 1,", "quantity below 1", True),
        ("“Account locked”", 'see "Account locked"', True),
        ("in a row", "twice in a row", True),
        ("below 1", "above 10", False),
        ("in a row", "in another row", False),
        ("", "anything", False),
    ],
)
def test_quotes_meet_when_one_holds_the_others_words(first: str, second: str, meet: bool) -> None:
    assert ev.quotes_meet(first, second) is meet
    assert ev.quotes_meet(second, first) is meet


def test_each_expected_case_is_found_once_whatever_the_order() -> None:
    entry = REFERENCE.entry("SHOP-5")  # AC-2: below 1 (either), above 10 (either), 1 to 10 (edge)
    whole = 'below 1 or above 10 Then the answer is 422 with the error "quantity must be an'
    whole += ' integer from 1 to 10"'
    answer = [
        proposal("AC-2", "edge", whole, "one"),  # fits all three
        proposal("AC-2", "neg", "below 1", "two"),  # fits only "below 1"
        proposal("AC-2", "neg", "above 10", "three"),  # fits only "above 10"
    ]

    for order in (answer, answer[::-1]):
        graded = ev.grade(entry, order)
        assert [g.outcome for g in graded] == ["found"] * 3
        assert sorted(g.case for g in graded) == [0, 1, 2]


def test_the_kind_must_fit_unless_the_case_says_either() -> None:
    entry = REFERENCE.entry("SHOP-4")  # AC-2: an edge, then an "either"

    graded = ev.grade(entry, [proposal("AC-2", "neg", "longer than 200 characters")] * 2)

    assert [g.outcome for g in graded] == ["found", "unreviewed"]
    assert graded[0].case == 1


def test_a_proposal_outside_the_expected_cases_is_looked_up_in_the_reviewed_ones() -> None:
    entry = REFERENCE.entry("SHAPE-8")  # a control
    reviewed = (
        ev.Reviewed("AC-1", "neg", "But the old discount is not applied", "ok", "its own words"),
        ev.Reviewed("AC-1", "either", "all its items are in stock", "invented"),
    )
    entry = ev.Entry(**{**entry.__dict__, "reviewed": reviewed})

    graded = ev.grade(
        entry,
        [
            proposal("AC-1", "neg", "the old discount is not applied"),
            proposal("AC-1", "edge", "all its items are in stock"),
            proposal("AC-1", "edge", "the quantities match the past order"),
        ],
    )

    assert [g.outcome for g in graded] == ["ok", "invented", "unreviewed"]


# --- Running -----------------------------------------------------------------------------


def test_the_oracle_meets_every_threshold_and_the_null_none(tmp_path: Path) -> None:
    gold = ev.run_set(REFERENCE, tmp_path / "gold", ev.fake_answerer("gold"), reps=1, echo=quiet)
    empty = ev.run_set(REFERENCE, tmp_path / "empty", ev.fake_answerer("empty"), reps=1, echo=quiet)

    totals, _ = ev.summarise(REFERENCE, gold)
    assert (totals.found, totals.expected, totals.invented, totals.rejected) == (45, 45, 0, 0)
    assert ev.judge(totals, REFERENCE.thresholds) == ev.Verdict(True, ())

    totals, _ = ev.summarise(REFERENCE, empty)
    assert (totals.found, totals.control_clean, totals.control_runs) == (0, 6, 6)
    verdict = ev.judge(totals, REFERENCE.thresholds)
    assert verdict.reasons == ("found 0% of the expected cases, below 70%",)


def test_a_story_is_drafted_like_the_cli_drafts_it() -> None:
    seen: list[Any] = []

    def answer(entry: Any, request: Any) -> AssistAnswer:
        seen.append(request)
        text = json.dumps(
            {
                "proposals": [
                    {
                        "criterion": "AC-2",
                        "kind": "neg",
                        "name": "quantity zero",
                        "quote": "below 1",
                        "steps": [
                            {"keyword": "When", "text": 'the client sends GET "/api/orders"'},
                            {"keyword": "Then", "text": "the response status is 422"},
                        ],
                    },
                    {
                        "criterion": "AC-9",
                        "kind": "neg",
                        "name": "no such criterion",
                        "quote": "x",
                        "steps": [{"keyword": "Then", "text": "x"}],
                    },
                ]
            }
        )
        return AssistAnswer(text, "claude-opus-5-5", 1000, 2000)

    row = ev.run_one(REFERENCE.entry("SHOP-5"), 0, answer)

    (request,) = seen
    document = json.loads(request.user)
    assert [c["id"] for c in document["story"]["criteria"]] == ["AC-1", "AC-2", "AC-3"]
    assert document["pages"].startswith("# Example Shop")
    assert (row.status, row.model, row.input_tokens, row.output_tokens) == (
        "ok",
        "claude-opus-5-5",
        1000,
        2000,
    )
    assert row.proposals == [
        {
            "criterion": "AC-2",
            "kind": "neg",
            "name": "SHOP-5/AC-2 quantity zero",
            "quote": "below 1",
            "steps": [
                {"keyword": "When", "text": 'the client sends GET "/api/orders"', "ready": True},
                {"keyword": "Then", "text": "the response status is 422", "ready": True},
            ],
        }
    ]
    assert row.rejected == [
        {
            "criterion": "AC-9",
            "name": "SHOP-5/AC-9 no such criterion",
            "reason": "not one of the criteria asked about",
        }
    ]


def test_a_second_run_skips_what_is_there_and_retries_errors(tmp_path: Path) -> None:
    calls: list[str] = []

    def flaky(entry: Any, request: Any) -> AssistAnswer:
        calls.append(entry.story.key)
        if entry.story.key == "SHOP-2" and calls.count("SHOP-2") == 1:
            raise AssistError("the Anthropic API is rate limited; try again later")
        if entry.story.key == "SHOP-3":
            raise CutOff("the answer was cut off at its length limit")
        answer: AssistAnswer = ev.fake_answerer("gold")(entry, request)
        return answer

    only = ["SHOP-1", "SHOP-2", "SHOP-3"]
    first = ev.run_set(REFERENCE, tmp_path, flaky, reps=1, only=only, echo=quiet)
    assert {k: r.status for (k, _), r in first.items()} == {
        "SHOP-1": "ok",
        "SHOP-2": "error",
        "SHOP-3": "cut_off",
    }

    second = ev.run_set(REFERENCE, tmp_path, flaky, reps=1, only=only, echo=quiet)

    assert calls == ["SHOP-1", "SHOP-2", "SHOP-3", "SHOP-2"]
    assert second[("SHOP-2", 0)].status == "ok"
    assert ev.read_rows(tmp_path / "results.jsonl") == second  # the newest row of each wins
    assert len((tmp_path / "results.jsonl").read_text().splitlines()) == 4


def test_an_unknown_story_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ev.EvalError, match="no such stories in the set: NOPE-1"):
        ev.run_set(REFERENCE, tmp_path, ev.fake_answerer("gold"), reps=1, only=["NOPE-1"])


def test_the_api_answer_carries_model_tokens_and_a_fallback(tmp_path: Path) -> None:
    # Imported here: collecting this file must not load an LLM client (test_vertical_slice).
    import anthropic

    answers = [
        {"model": "claude-opus-5-5", "stop_reason": "end_turn"},
        {"model": "claude-opus-4-8", "stop_reason": "end_turn"},  # the API's fallback answered
        {"model": "claude-opus-5-5", "stop_reason": "refusal"},
    ]

    def handle(request: httpx2.Request) -> httpx2.Response:
        fields = answers.pop(0)
        refused = fields["stop_reason"] == "refusal"
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "content": [] if refused else [{"type": "text", "text": '{"proposals": []}'}],
                "stop_sequence": None,
                "usage": {"input_tokens": 2000, "output_tokens": 5000},
                **({"stop_details": {"type": "refusal", "category": "cyber"}} if refused else {}),
                **fields,
            },
        )

    client = anthropic.Anthropic(
        api_key="sk-ant-test",
        max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(handle)),
    )
    rows = ev.run_set(
        REFERENCE,
        tmp_path,
        ev.api_answerer("claude-opus-5-5", client),
        reps=1,
        only=["SHOP-7", "SHOP-8", "DECK-8"],
        echo=quiet,
    )

    assert sorted(r.status for r in rows.values()) == ["declined", "ok", "ok"]
    totals, _ = ev.summarise(REFERENCE, rows, "claude-opus-5-5")
    assert (totals.fell_back, totals.declined, totals.control_clean) == (1, 1, 2)
    # 2000 in and 5000 out at 4 and 20 USD, and at 5 and 25 USD per million tokens
    assert totals.cost_usd == pytest.approx(0.108 + 0.135)
    text, verdict = ev.render_summary(REFERENCE, rows, "claude-opus-5-5")
    assert "1 answered by a fallback model" in text
    assert "the model declined 1 times" in verdict.reasons
    assert "declined: the model declined to propose cases (cyber)" in text


# --- Report and command line -------------------------------------------------------------


def test_the_summary_lists_proposals_to_review(tmp_path: Path) -> None:
    def answer(entry: Any, request: Any) -> AssistAnswer:
        case = {
            "criterion": "AC-1",
            "kind": "neg",
            "name": "inactive code",
            "quote": "kod RABAT10 jest aktywny",
            "steps": [{"keyword": "Then", "text": "cena się nie zmienia"}],
        }
        return AssistAnswer(json.dumps({"proposals": [case]}), "claude-opus-5-5", 1, 1)

    rows = ev.run_set(REFERENCE, tmp_path, answer, reps=2, only=["SHAPE-6"], echo=quiet)
    text, verdict = ev.render_summary(REFERENCE, rows)

    assert "2 proposals are not reviewed yet (see below)" in verdict.reasons
    snippet = (
        '{"criterion": "AC-1", "kind": "neg", "quote": "kod RABAT10 jest aktywny", "verdict": "?"}'
    )
    assert text.count(snippet) == 1  # once, though both runs proposed it
    assert "| SHAPE-6 (control) | 1 | ok | 0 of 0 | 1 | 0 | 1 | 0 |" in text


def test_the_command_line_runs_the_fake_set_and_needs_paid_for_the_api(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert ev.main(["run", "--out", str(tmp_path), "--fake", "gold", "--reps", "1"]) == 0
    assert "**On by default: yes**" in (tmp_path / "summary.md").read_text()
    assert ev.main(["report", "--out", str(tmp_path)]) == 0
    assert ev.main(["check"]) == 0

    with pytest.raises(SystemExit) as error:
        ev.main(["run", "--out", str(tmp_path)])
    assert error.value.code == 2
    assert "one of the arguments --fake --paid is required" in capsys.readouterr().err

    assert ev.main(["report", "--out", str(tmp_path / "nothing")]) == 1
