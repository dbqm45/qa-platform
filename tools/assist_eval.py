"""The reference set of ``qa scenario draft --assist`` (evals/assist): check, review, run, grade.

  uv run python tools/assist_eval.py check
      The set holds together: every story reads like a ``--file`` story, every expected case
      quotes its criterion word for word, and evals/assist/gold.md is up to date.
  uv run python tools/assist_eval.py review
      Writes evals/assist/gold.md, the expected cases for a person to read.
  uv run python tools/assist_eval.py run --out DIR --fake gold|empty [--reps N] [--only KEYS]
      Runs the set without the API: "gold" answers with the expected cases (must grade 100%),
      "empty" with none (must grade 0%). Free; CI runs both.
  uv run python tools/assist_eval.py run --out DIR --paid [--model M] [--reps 2] [--only KEYS]
      Asks the Anthropic API, exactly as ``qa scenario draft --assist --yes`` would, once per
      story and repetition. This costs money: never without --paid. Each answer is written to
      DIR/results.jsonl as soon as it comes; a second run skips what is there and retries errors.
  uv run python tools/assist_eval.py report --out DIR
      Grades DIR/results.jsonl against evals/assist/gold.json as it is now, writes
      DIR/summary.md and says whether --assist meets the thresholds to be on by default.

A proposal is found when it has an expected case's criterion and kind (or the case says
"either") and its quote and the case's share a run of words (one holds the other). A proposal
that matches no expected case is looked up in the story's "reviewed" list (verdict "ok" or
"invented"); one that is not there yet is "unreviewed", and summary.md lists it for a person.

Exit codes: 0 done (report: thresholds met), 1 refused or not met, 2 usage.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from qa_core.scenarios.assisting import (
    MAX_PAGES_BYTES,
    MAX_PER_CRITERION,
    AssistError,
    assist_request,
    check_proposals,
    parse_proposals,
)
from qa_core.scenarios.drafting import DraftScenario, draft_scenario, one_line
from qa_execution.assist import DEFAULT_MODEL, AssistAnswer, CutOff, Declined, request_answer
from qa_execution.builtin import builtin_registry
from qa_execution.definition import StorySourceError, read_story_file
from qa_schemas.story import Story

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "evals/assist"

KINDS = ("neg", "edge", "either")
VERDICTS = ("ok", "invented")
SOURCES = ("example-shop", "sprintdeck", "story-shape")
STATUSES = ("ok", "declined", "cut_off", "error")
PRICES = {  # USD per million tokens, input and output (claude-api skill, 2026-11)
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}
_QUOTES = str.maketrans({"\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2018": "'", "\u2019": "'"})
_WORD = re.compile(r"\w+")


class EvalError(Exception):
    """The set or a run cannot be used; the message says why."""


# --- The set -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    criterion: str
    kind: str
    quote: str
    checks: str


@dataclass(frozen=True)
class Reviewed:
    criterion: str
    kind: str
    quote: str
    verdict: str
    note: str = ""


@dataclass(frozen=True)
class Entry:
    story: Story
    source: str
    origin: str | None
    pages_file: str | None
    pages: str | None
    cases: tuple[Case, ...]
    reviewed: tuple[Reviewed, ...]

    @property
    def control(self) -> bool:
        """No criterion gives a reason for a case: the right answer is none."""
        return not self.cases


@dataclass(frozen=True)
class Thresholds:
    recall_min: float
    invented_max: float
    controls_clean_min: float
    rejected_max: float
    declined_max: int


@dataclass(frozen=True)
class ReferenceSet:
    entries: tuple[Entry, ...]
    thresholds: Thresholds

    def entry(self, key: str) -> Entry:
        for entry in self.entries:
            if entry.story.key == key:
                return entry
        raise EvalError(f"no story {key} in the set")


def load_set(root: Path = EVALS) -> ReferenceSet:
    """evals/assist: gold.json with the stories it names (``stories/<KEY>.json``)."""
    try:
        data = json.loads((root / "gold.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise EvalError(f"cannot read {root / 'gold.json'}: {error}") from None
    limits = data["thresholds"]
    thresholds = Thresholds(
        recall_min=float(limits["recall_min"]),
        invented_max=float(limits["invented_max"]),
        controls_clean_min=float(limits["controls_clean_min"]),
        rejected_max=float(limits["rejected_max"]),
        declined_max=int(limits["declined_max"]),
    )
    entries = []
    for item in data["stories"]:
        key = item["key"]
        try:
            story = read_story_file(root / "stories" / f"{key}.json", key)
        except StorySourceError as error:
            raise EvalError(str(error)) from None
        pages_file = item.get("pages")
        pages = (root / pages_file).read_text(encoding="utf-8") if pages_file else None
        entries.append(
            Entry(
                story=story,
                source=item["source"],
                origin=item.get("origin"),
                pages_file=pages_file,
                pages=pages,
                cases=tuple(Case(**case) for case in item["cases"]),
                reviewed=tuple(Reviewed(**review) for review in item.get("reviewed", ())),
            )
        )
    return ReferenceSet(tuple(entries), thresholds)


def check_set(reference: ReferenceSet, root: Path = EVALS) -> list[str]:
    """What does not hold in the set; empty when it is usable."""
    problems: list[str] = []
    keys = [entry.story.key for entry in reference.entries]
    if len(set(keys)) != len(keys):
        problems.append("a story is listed twice in gold.json")
    files = {path.stem for path in (root / "stories").glob("*.json")}
    for extra in sorted(files - set(keys)):
        problems.append(f"stories/{extra}.json is not in gold.json")
    for entry in reference.entries:
        key = entry.story.key
        criteria = {criterion.id: criterion.text for criterion in entry.story.criteria}
        if entry.source not in SOURCES:
            problems.append(f"{key}: source {entry.source!r} is not one of {', '.join(SOURCES)}")
        if entry.pages is not None and len(entry.pages.encode()) > MAX_PAGES_BYTES:
            problems.append(f"{key}: {entry.pages_file} is larger than --assist takes")
        counts: dict[str, int] = {}
        items: list[Case | Reviewed] = [*entry.cases, *entry.reviewed]
        for item in items:
            where = f"{key} {item.criterion} {item.quote!r}"
            text = criteria.get(item.criterion)
            if text is None:
                problems.append(f"{where}: {key} has no {item.criterion}")
                continue
            if _normal(item.quote) not in _normal(text):
                problems.append(f"{where}: the quote is not in {item.criterion}'s text")
            if item.kind not in KINDS:
                problems.append(f"{where}: kind {item.kind!r} is not one of {', '.join(KINDS)}")
        for case in entry.cases:
            counts[case.criterion] = counts.get(case.criterion, 0) + 1
        for criterion, count in counts.items():
            if count > MAX_PER_CRITERION:
                problems.append(
                    f"{key} {criterion}: {count} expected cases, but --assist keeps at most "
                    f"{MAX_PER_CRITERION}"
                )
        for review in entry.reviewed:
            if review.verdict not in VERDICTS:
                problems.append(f"{key} {review.criterion}: verdict {review.verdict!r}")
    gold_md = root / "gold.md"
    if not gold_md.is_file() or gold_md.read_text(encoding="utf-8") != render_gold(reference):
        problems.append("gold.md is not up to date: run `tools/assist_eval.py review`")
    return problems


# --- Matching and grading ------------------------------------------------------------------


def _normal(text: str) -> str:
    return one_line(text).translate(_QUOTES)


def _words(text: str) -> tuple[str, ...]:
    return tuple(_WORD.findall(_normal(text).casefold()))


def quotes_meet(first: str, second: str) -> bool:
    """One quote's words are a run of the other's (case, quotes and punctuation aside)."""
    a, b = _words(first), _words(second)
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    if not short:
        return False
    return any(long[i : i + len(short)] == short for i in range(len(long) - len(short) + 1))


def _kind_fits(expected: str, proposed: str) -> bool:
    return expected == "either" or expected == proposed


Outcome = Literal["found", "ok", "invented", "unreviewed"]


@dataclass(frozen=True)
class Graded:
    criterion: str
    kind: str
    name: str
    quote: str
    outcome: Outcome
    case: int | None = None
    """The expected case found (its index in the story's cases)."""


def grade(entry: Entry, proposals: Sequence[dict[str, Any]]) -> list[Graded]:
    """Each accepted proposal against the story's expected cases, then its reviewed ones.

    Proposals and expected cases are paired one to one, as many pairs as possible (a
    maximum matching), so the order of the answer never changes the grade.
    """
    fits = [
        [
            index
            for index, case in enumerate(entry.cases)
            if case.criterion == proposal["criterion"]
            and _kind_fits(case.kind, proposal["kind"])
            and quotes_meet(case.quote, proposal["quote"])
        ]
        for proposal in proposals
    ]
    owner: dict[int, int] = {}  # expected case -> proposal

    def place(which: int, seen: set[int]) -> bool:
        for case in fits[which]:
            if case in seen:
                continue
            seen.add(case)
            if case not in owner or place(owner[case], seen):
                owner[case] = which
                return True
        return False

    for which in range(len(proposals)):
        place(which, set())
    found = {proposal: case for case, proposal in owner.items()}

    graded: list[Graded] = []
    for index, proposal in enumerate(proposals):
        criterion, kind, quote = proposal["criterion"], proposal["kind"], proposal["quote"]
        if index in found:
            graded.append(Graded(criterion, kind, proposal["name"], quote, "found", found[index]))
            continue
        review = next(
            (
                review
                for review in entry.reviewed
                if review.criterion == criterion
                and _kind_fits(review.kind, kind)
                and quotes_meet(review.quote, quote)
            ),
            None,
        )
        outcome: Outcome = (
            "unreviewed" if review is None else "ok" if review.verdict == "ok" else "invented"
        )
        graded.append(Graded(criterion, kind, proposal["name"], quote, outcome))
    return graded


# --- Running -------------------------------------------------------------------------------


@dataclass
class Row:
    key: str
    rep: int
    status: str
    model: str | None = None
    error: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0
    proposals: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[dict[str, str]] = field(default_factory=list)

    def as_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False)


Answerer = Callable[[Entry, Any], AssistAnswer]
"""Gives the model's answer to one story's request (the API, or a fake)."""


def fake_answerer(kind: Literal["gold", "empty"]) -> Answerer:
    """Answers with the expected cases (an oracle) or with none (a null), without the API."""

    def answer(entry: Entry, _request: Any) -> AssistAnswer:
        proposals = []
        if kind == "gold":
            for index, case in enumerate(entry.cases, 1):
                proposals.append(
                    {
                        "criterion": case.criterion,
                        "kind": "neg" if case.kind == "either" else case.kind,
                        "name": f"expected case {index}",
                        "quote": case.quote,
                        "steps": [{"keyword": "Then", "text": case.checks}],
                    }
                )
        return AssistAnswer(json.dumps({"proposals": proposals}), f"fake-{kind}", 0, 0)

    return answer


def api_answerer(model: str, client: Any = None) -> Answerer:
    def answer(_entry: Entry, request: Any) -> AssistAnswer:
        return request_answer(request, model=model, client=client)

    return answer


def run_one(entry: Entry, rep: int, answerer: Answerer) -> Row:
    """One story as ``qa scenario draft KEY --assist --yes`` would draft it."""
    story = entry.story
    registry = builtin_registry()
    drafts = [draft_scenario(story, criterion, registry) for criterion in story.criteria]
    criteria = [draft.criterion for draft in drafts]
    started = time.monotonic()
    try:
        request = assist_request(story, criteria, registry, entry.pages)
        answer = answerer(entry, request)
    except Declined as error:
        return Row(story.key, rep, "declined", error=str(error), latency_s=_since(started))
    except CutOff as error:
        return Row(story.key, rep, "cut_off", error=str(error), latency_s=_since(started))
    except AssistError as error:
        return Row(story.key, rep, "error", error=str(error), latency_s=_since(started))
    row = Row(
        story.key,
        rep,
        "ok",
        model=answer.model,
        input_tokens=answer.input_tokens,
        output_tokens=answer.output_tokens,
        latency_s=_since(started),
    )
    try:
        checked = check_proposals(
            story,
            criteria,
            parse_proposals(answer.text),
            registry,
            taken=[draft.name for draft in drafts],
        )
    except AssistError as error:
        row.status, row.error = "error", str(error)
        return row
    row.proposals = [_proposal(case) for case in checked.accepted]
    row.rejected = [
        {"criterion": r.criterion, "name": r.name, "reason": r.reason} for r in checked.rejected
    ]
    return row


def _proposal(case: DraftScenario) -> dict[str, Any]:
    return {
        "criterion": case.criterion.id,
        "kind": case.kind,
        "name": case.name,
        "quote": case.quote or "",
        "steps": [
            {"keyword": step.keyword, "text": step.text, "ready": step.ready} for step in case.steps
        ],
    }


def _since(started: float) -> float:
    return round(time.monotonic() - started, 2)


def read_rows(path: Path) -> dict[tuple[str, int], Row]:
    """The newest row of each story and repetition in a results.jsonl."""
    rows: dict[tuple[str, int], Row] = {}
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = Row(**json.loads(line))
            rows[(row.key, row.rep)] = row
    return rows


def run_set(
    reference: ReferenceSet,
    out: Path,
    answerer: Answerer,
    *,
    reps: int,
    only: Iterable[str] = (),
    jobs: int = 1,
    echo: Callable[[str], None] = print,
) -> dict[tuple[str, int], Row]:
    """Each story ``reps`` times; what results.jsonl already holds (but errors) is skipped."""
    out.mkdir(parents=True, exist_ok=True)
    results = out / "results.jsonl"
    rows = read_rows(results)
    wanted = set(only)
    entries = [e for e in reference.entries if not wanted or e.story.key in wanted]
    missing = wanted - {entry.story.key for entry in entries}
    if missing:
        raise EvalError(f"no such stories in the set: {', '.join(sorted(missing))}")
    todo = [
        (entry, rep)
        for entry in entries
        for rep in range(reps)
        if (entry.story.key, rep) not in rows or rows[(entry.story.key, rep)].status == "error"
    ]
    echo(f"{len(todo)} to run, {len(entries) * reps - len(todo)} already in {results}")
    lock = threading.Lock()

    def work(item: tuple[Entry, int]) -> None:
        entry, rep = item
        row = run_one(entry, rep, answerer)
        with lock:
            with results.open("a", encoding="utf-8") as stream:
                stream.write(row.as_json() + "\n")
            rows[(row.key, row.rep)] = row
            note = f": {row.error}" if row.error else f", {len(row.proposals)} kept"
            echo(f"  {row.key} #{row.rep} {row.status}{note}")

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        list(pool.map(work, todo))
    return rows


# --- Report --------------------------------------------------------------------------------


@dataclass
class Totals:
    runs: int = 0
    expected: int = 0
    found: int = 0
    accepted: int = 0
    ok: int = 0
    invented: int = 0
    unreviewed: int = 0
    rejected: int = 0
    steps: int = 0
    ready_steps: int = 0
    control_runs: int = 0
    control_clean: int = 0
    declined: int = 0
    cut_off: int = 0
    errors: int = 0
    fell_back: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    unpriced: int = 0
    latency_s: float = 0.0


def _share(part: float, whole: float) -> float | None:
    return part / whole if whole else None


@dataclass(frozen=True)
class Verdict:
    met: bool
    reasons: tuple[str, ...]


def summarise(
    reference: ReferenceSet, rows: dict[tuple[str, int], Row], model: str | None = None
) -> tuple[Totals, list[tuple[Entry, Row, list[Graded]]]]:
    totals = Totals()
    graded_rows: list[tuple[Entry, Row, list[Graded]]] = []
    for (key, _rep), row in sorted(rows.items()):
        entry = reference.entry(key)
        graded = grade(entry, row.proposals) if row.status == "ok" else []
        graded_rows.append((entry, row, graded))
        totals.runs += 1
        totals.expected += len(entry.cases)
        totals.latency_s += row.latency_s
        totals.input_tokens += row.input_tokens
        totals.output_tokens += row.output_tokens
        if row.model and model and row.model != model:
            totals.fell_back += 1
        price = PRICES.get(row.model or "")
        if price is not None:
            totals.cost_usd += (row.input_tokens * price[0] + row.output_tokens * price[1]) / 1e6
        elif row.input_tokens or row.output_tokens:
            totals.unpriced += 1
        if entry.control:
            totals.control_runs += 1
            totals.control_clean += row.status == "ok" and not row.proposals
        if row.status == "declined":
            totals.declined += 1
        elif row.status == "cut_off":
            totals.cut_off += 1
        elif row.status == "error":
            totals.errors += 1
        totals.accepted += len(row.proposals)
        totals.rejected += len(row.rejected)
        for proposal in row.proposals:
            totals.steps += len(proposal["steps"])
            totals.ready_steps += sum(1 for step in proposal["steps"] if step["ready"])
        for item in graded:
            if item.outcome == "found":
                totals.found += 1
            elif item.outcome == "ok":
                totals.ok += 1
            elif item.outcome == "invented":
                totals.invented += 1
            else:
                totals.unreviewed += 1
    return totals, graded_rows


def judge(totals: Totals, limits: Thresholds) -> Verdict:
    """Whether --assist may be on by default, and what stands in the way."""
    reasons = []
    recall = _share(totals.found, totals.expected) or 0.0
    invented = _share(totals.invented, totals.accepted) or 0.0
    clean = _share(totals.control_clean, totals.control_runs) or 0.0
    rejected = _share(totals.rejected, totals.accepted + totals.rejected) or 0.0
    if totals.unreviewed:
        reasons.append(f"{totals.unreviewed} proposals are not reviewed yet (see below)")
    if totals.errors:
        reasons.append(f"{totals.errors} runs failed; run again to retry them")
    if recall < limits.recall_min:
        reasons.append(f"found {recall:.0%} of the expected cases, below {limits.recall_min:.0%}")
    if invented > limits.invented_max:
        reasons.append(
            f"{invented:.0%} of kept cases are invented, above {limits.invented_max:.0%}"
        )
    if clean < limits.controls_clean_min:
        reasons.append(
            f"{clean:.0%} of control runs had no proposal, below {limits.controls_clean_min:.0%}"
        )
    if rejected > limits.rejected_max:
        reasons.append(f"the checks rejected {rejected:.0%}, above {limits.rejected_max:.0%}")
    if totals.declined > limits.declined_max:
        reasons.append(f"the model declined {totals.declined} times")
    return Verdict(not reasons, tuple(reasons))


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def render_summary(
    reference: ReferenceSet,
    rows: dict[tuple[str, int], Row],
    model: str | None = None,
) -> tuple[str, Verdict]:
    totals, graded_rows = summarise(reference, rows, model)
    verdict = judge(totals, reference.thresholds)
    limits = reference.thresholds
    models = sorted({row.model for row in rows.values() if row.model})
    cost = f"{totals.cost_usd:.2f} USD" + (
        f" (+{totals.unpriced} runs of a model without a price)" if totals.unpriced else ""
    )
    lines = [
        "# --assist on the reference set",
        "",
        f"Runs: {totals.runs} ({len({k for k, _ in rows})} stories); models: "
        f"{', '.join(models) or 'none'}"
        + (f"; {totals.fell_back} answered by a fallback model" if totals.fell_back else ""),
        "",
        "| Measure | Value | Threshold |",
        "|---|---|---|",
        f"| Expected cases found | {totals.found} of {totals.expected} "
        f"({_percent(_share(totals.found, totals.expected))}) | at least {limits.recall_min:.0%} |",
        f"| Kept cases invented | {totals.invented} of {totals.accepted} "
        f"({_percent(_share(totals.invented, totals.accepted))}) "
        f"| at most {limits.invented_max:.0%} |",
        f"| Kept cases also fine | {totals.ok} | |",
        f"| Kept cases not reviewed | {totals.unreviewed} | none |",
        f"| Control runs without proposals | {totals.control_clean} of {totals.control_runs} "
        f"({_percent(_share(totals.control_clean, totals.control_runs))}) "
        f"| at least {limits.controls_clean_min:.0%} |",
        f"| Rejected by the checks | {totals.rejected} of {totals.accepted + totals.rejected} "
        f"({_percent(_share(totals.rejected, totals.accepted + totals.rejected))}) "
        f"| at most {limits.rejected_max:.0%} |",
        f"| Steps from the dictionary | {totals.ready_steps} of {totals.steps} "
        f"({_percent(_share(totals.ready_steps, totals.steps))}) | |",
        f"| Declined / cut off / failed | {totals.declined} / {totals.cut_off} / "
        f"{totals.errors} | at most {limits.declined_max} declined |",
        f"| Tokens in / out | {totals.input_tokens} / {totals.output_tokens} | |",
        f"| Cost | {cost} | |",
        f"| Mean time per answer | {totals.latency_s / totals.runs if totals.runs else 0:.1f} s "
        "| |",
        "",
        "**On by default: " + ("yes**" if verdict.met else "not yet**"),
        *(f"- {reason}" for reason in verdict.reasons),
        "",
        "## Per story",
        "",
        "| Story | Run | Status | Found | Kept | Invented | Not reviewed | Rejected |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for entry, row, graded in graded_rows:
        found = sum(1 for g in graded if g.outcome == "found")
        lines.append(
            f"| {entry.story.key}{' (control)' if entry.control else ''} | {row.rep} "
            f"| {row.status} | {found} of {len(entry.cases)} | {len(row.proposals)} "
            f"| {sum(1 for g in graded if g.outcome == 'invented')} "
            f"| {sum(1 for g in graded if g.outcome == 'unreviewed')} | {len(row.rejected)} |"
        )
    unreviewed = [
        (entry, g)
        for entry, _row, graded in graded_rows
        for g in graded
        if g.outcome == "unreviewed"
    ]
    if unreviewed:
        lines += [
            "",
            "## Not reviewed yet",
            "",
            "Each line is a kept case no expected case covers. Judge it by the criterion alone and "
            'add it to that story\'s "reviewed" list in evals/assist/gold.json with "verdict": '
            '"ok" (a sound case the criterion justifies) or "invented" (it assumes behaviour '
            "the criterion does not state); then run `review` and `report` again.",
            "",
        ]
        seen: set[tuple[str, str, str, str]] = set()
        for entry, g in unreviewed:
            marker = (entry.story.key, g.criterion, g.kind, _normal(g.quote))
            if marker in seen:
                continue
            seen.add(marker)
            snippet = json.dumps(
                {"criterion": g.criterion, "kind": g.kind, "quote": g.quote, "verdict": "?"},
                ensure_ascii=False,
            )
            lines.append(f"- {entry.story.key} `{g.name}`: `{snippet}`")
    errors = [(entry, row) for entry, row, _graded in graded_rows if row.error]
    if errors:
        lines += ["", "## Errors", ""]
        lines += [
            f"- {entry.story.key} #{row.rep} {row.status}: {row.error}" for entry, row in errors
        ]
    return "\n".join(lines) + "\n", verdict


# --- gold.md -------------------------------------------------------------------------------


def _cell(text: str) -> str:
    return one_line(text).replace("|", "\\|")


def _fence(text: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def render_gold(reference: ReferenceSet) -> str:
    """The expected cases of every story, for a person to read (evals/assist/gold.md)."""
    entries = reference.entries
    controls = sum(1 for entry in entries if entry.control)
    lines = [
        "# Reference set of `--assist`: the expected cases",
        "",
        "Generated by `uv run python tools/assist_eval.py review` from `gold.json` and `stories/`;",
        "do not edit by hand. How the set is built and used: [README.md](README.md).",
        "",
        f"{len(entries)} stories, {controls} of them controls (no criterion gives a reason for a "
        f"case), {sum(len(entry.cases) for entry in entries)} expected cases.",
        "",
        "| Story | Source | Criteria | Expected cases |",
        "|---|---|---|---|",
    ]
    for entry in entries:
        origin = f" ({entry.origin})" if entry.origin else ""
        expected = "control: none" if entry.control else str(len(entry.cases))
        lines.append(
            f"| [{entry.story.key}](#{entry.story.key.lower()}) | {entry.source}{origin} "
            f"| {len(entry.story.criteria)} | {expected} |"
        )
    for entry in entries:
        story = entry.story
        lines += ["", f"## {story.key}", "", f"**{_cell(story.title)}**"]
        details = [f"source: {entry.source}" + (f" ({entry.origin})" if entry.origin else "")]
        if entry.pages_file:
            details.append(f"pages map: `{entry.pages_file}`")
        lines += ["", "; ".join(details)]
        for criterion in story.criteria:
            fence = _fence(criterion.text)
            lines += [
                "",
                f"{criterion.id} ({criterion.format}):",
                "",
                fence,
                criterion.text,
                fence,
            ]
        lines.append("")
        if entry.control:
            lines.append("Expected: no case (control).")
        else:
            lines += ["| Criterion | Kind | Quote | What the case checks |", "|---|---|---|---|"]
            lines += [
                f"| {case.criterion} | {case.kind} | {_cell(case.quote)} | {_cell(case.checks)} |"
                for case in entry.cases
            ]
        if entry.reviewed:
            lines += [
                "",
                "Reviewed proposals:",
                "",
                "| Criterion | Kind | Quote | Verdict | Note |",
                "|---|---|---|---|---|",
            ]
            lines += [
                f"| {r.criterion} | {r.kind} | {_cell(r.quote)} | {r.verdict} | {_cell(r.note)} |"
                for r in entry.reviewed
            ]
    return "\n".join(lines) + "\n"


# --- Command line --------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="assist_eval.py", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="check that the set holds together")
    commands.add_parser("review", help="write evals/assist/gold.md")
    run = commands.add_parser("run", help="run the set (--fake, or --paid with the API)")
    run.add_argument("--out", type=Path, required=True)
    answers = run.add_mutually_exclusive_group(required=True)
    answers.add_argument("--fake", choices=("gold", "empty"))
    answers.add_argument("--paid", action="store_true", help="call the Anthropic API (costs money)")
    run.add_argument("--model", default=DEFAULT_MODEL)
    run.add_argument("--reps", type=int, default=2)
    run.add_argument("--only", default="", help="comma-separated story keys")
    run.add_argument("--jobs", type=int, default=4)
    report = commands.add_parser("report", help="grade a run")
    report.add_argument("--out", type=Path, required=True)
    report.add_argument("--model", default=None, help="the model asked (to count fallbacks)")
    args = parser.parse_args(argv)

    try:
        reference = load_set()
        if args.command == "check":
            problems = check_set(reference)
            for problem in problems:
                print(f"✗ {problem}", file=sys.stderr)
            if problems:
                return 1
            entries = reference.entries
            print(
                f"✓ {len(entries)} stories, {sum(1 for e in entries if e.control)} controls, "
                f"{sum(len(e.cases) for e in entries)} expected cases"
            )
            return 0
        if args.command == "review":
            (EVALS / "gold.md").write_text(render_gold(reference), encoding="utf-8")
            print(f"wrote {EVALS / 'gold.md'}")
            return 0
        if args.command == "run":
            if args.reps < 1:
                parser.error("--reps must be at least 1")
            answerer = api_answerer(args.model) if args.paid else fake_answerer(args.fake)
            only = [key.strip() for key in args.only.split(",") if key.strip()]
            run_set(reference, args.out, answerer, reps=args.reps, only=only, jobs=args.jobs)
        rows = read_rows(args.out / "results.jsonl")
        if not rows:
            raise EvalError(f"{args.out / 'results.jsonl'} has no runs")
        asked = args.model if args.command == "report" or args.paid else None
        text, verdict = render_summary(reference, rows, asked)
        (args.out / "summary.md").write_text(text, encoding="utf-8")
        print(text, end="")
        return 0 if verdict.met else 1
    except EvalError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
