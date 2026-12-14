"""Scenario drafts from a story's acceptance criteria, without an LLM (``qa scenario draft``).

docs/plan-scenario-draft.pl.md, step D3. Each criterion with an ``AC-n`` id gives
one positive scenario. A criterion with Given/When/Then parts (GWT or EARS)
becomes steps: a sentence that matches exactly one step of qa's dictionary is a
ready step, any other is kept as written under a ``# TODO`` comment, so
compilation shows the scenario as blocked rather than green. A criterion
without parts gets one placeholder step. Nothing is guessed: the requirement
is the oracle, never the application.

Every value from the story ends up on one line (whitespace collapsed), so a
title or a criterion can never add a line of its own to the file.
"""

import re
import textwrap
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

from qa_core.scenarios.compilation import CompilationReport, compile_documents
from qa_core.scenarios.parsing import parse_document
from qa_core.scenarios.validation import validate_result
from qa_core.steps.registry import StepRegistry
from qa_core.steps.resolution import resolve_step
from qa_schemas.enums import IssueSeverity, ScenarioFormat, StepKind
from qa_schemas.scenario import ScenarioDocument, content_hash
from qa_schemas.story import AcceptanceCriterion, Story

TODO_COMMENT = "# TODO: not a qa step yet; rewrite it with the steps in docs/steps.md"
NAME_LENGTH = 80
COMMENT_WIDTH = 100
_KEYWORD = re.compile(r"^(?:given|when|then|and|but)\s+", re.IGNORECASE)
_QUOTES = str.maketrans({"\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2018": "'", "\u2019": "'"})


class Automate(StrEnum):
    """Gate 1's answer for one criterion."""

    YES = "yes"
    """Draft its scenario."""
    NO = "no"
    """Not automated (appearance, a person's judgement); noted in the file's header."""
    LATER = "later"
    """Not now (a system that is not there, an unclear requirement); noted in the header."""


@dataclass(frozen=True)
class DraftStep:
    keyword: str
    """``Given``, ``When``, ``Then`` or ``And``."""
    text: str
    ready: bool
    """It matches exactly one step of qa's dictionary."""


@dataclass(frozen=True)
class DraftScenario:
    criterion: AcceptanceCriterion
    name: str
    """``KEY/AC-n <what it checks>``: the name DI Definition reads."""
    steps: tuple[DraftStep, ...]
    kind: str = "pos"
    """Its tag: ``pos``, or ``neg``/``edge`` for a case proposed with ``--assist``."""
    quote: str | None = None
    """``--assist`` only: the words of the criterion the case comes from."""

    @property
    def todo(self) -> int:
        """Steps still to write with qa's dictionary."""
        return sum(1 for step in self.steps if not step.ready)


def one_line(text: str) -> str:
    """``text`` with every run of whitespace (newlines included) as one space."""
    return " ".join(text.split())


def draft_scenario(
    story: Story, criterion: AcceptanceCriterion, registry: StepRegistry
) -> DraftScenario:
    """The positive scenario of one criterion."""
    parts: list[tuple[str, StepKind, str]] = []
    for index, given in enumerate(criterion.given):
        parts.append(("Given" if index == 0 else "And", StepKind.PRECONDITION, given))
    if criterion.when:
        parts.append(("When", StepKind.ACTION, criterion.when))
    for index, then in enumerate(criterion.then):
        parts.append(("Then" if index == 0 else "And", StepKind.EXPECTATION, then))

    steps = tuple(
        _step(keyword, kind, sentence, registry)
        for keyword, kind, text in parts
        if (sentence := _sentence(text))
    )
    if not any(step.keyword == "Then" for step in steps):
        # no observable result: free text, or parts without one
        steps = (DraftStep("Then", f"TODO: the steps of {criterion.id}", ready=False),)
    summary = _sentence(criterion.then[0]) if criterion.then else ""
    return DraftScenario(
        criterion=criterion,
        name=_name(f"{story.key}/{criterion.id} {summary or one_line(criterion.text)}"),
        steps=steps,
    )


def _sentence(text: str) -> str:
    """One step's text: one line, without a leading keyword or a final full stop."""
    sentence = _KEYWORD.sub("", one_line(text))
    return sentence[:-1].rstrip() if sentence.endswith(".") else sentence


def match_step(keyword: str, kind: StepKind, sentence: str, registry: StepRegistry) -> DraftStep:
    """A step: ready when the sentence (or a variant of its case or quotes) is a qa step."""
    return _step(keyword, kind, _sentence(sentence), registry)


def _step(keyword: str, kind: StepKind, sentence: str, registry: StepRegistry) -> DraftStep:
    lowered = sentence[:1].lower() + sentence[1:]
    for candidate in dict.fromkeys(
        (sentence, lowered, sentence.translate(_QUOTES), lowered.translate(_QUOTES))
    ):
        if resolve_step(registry, candidate, kind).definition is not None:
            return DraftStep(keyword, candidate, ready=True)
    return DraftStep(keyword, sentence, ready=False)


def scenario_name(text: str) -> str:
    """A scenario's name: one line of at most ``NAME_LENGTH`` characters."""
    return _name(text)


def _name(text: str) -> str:
    text = one_line(text)
    if len(text) <= NAME_LENGTH:
        return text
    cut = text[: NAME_LENGTH - 1].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:") + "…"


def render_feature(
    story: Story,
    scenarios: Sequence[DraftScenario],
    left_out: Mapping[str, Automate],
    *,
    origin: str,
    forced: bool = False,
) -> str:
    """The ``.feature`` file: header comments, ``@KEY`` and one scenario per criterion drafted."""
    lines = [f"# Drafted by `qa scenario draft {story.key}` from {one_line(origin)}."]
    if any(scenario.todo for scenario in scenarios):
        lines.append(
            "# Steps under a TODO comment are not qa steps yet: their scenarios compile as blocked."
        )
    if forced:
        reasons = "; ".join(one_line(reason) for reason in story.blocking) or "no reason given"
        lines.append(f"# Drafted although the story is not ready (--force): {reasons}.")
    texts = {criterion.id: criterion.text for criterion in story.criteria}
    for ac, answer in left_out.items():
        lines += left_out_lines(ac, answer, texts.get(ac, ""))
    lines += [f"@{story.key}", f"Feature: {story.key} {one_line(story.title)}"]

    for scenario in scenarios:
        lines.append("")
        lines += scenario_lines(story, scenario)
    return "\n".join(lines) + "\n"


def scenario_lines(story: Story, scenario: DraftScenario) -> list[str]:
    """One drafted scenario: the criterion's comment, its tags, its name and its steps."""
    lines = criterion_comment(scenario.criterion.id, scenario.criterion.text)
    if scenario.quote is not None:
        lines += comment_lines(f'Proposed by --assist from: "{one_line(scenario.quote)}"')
    lines.append(f"  @{story.key}:{scenario.criterion.id} @{scenario.kind}")
    lines.append(f"  Scenario: {scenario.name}")
    for step in scenario.steps:
        if not step.ready:
            lines.append(f"    {TODO_COMMENT}")
        lines.append(f"    {step.keyword} {step.text}")
    return lines


def criterion_comment(ac: str, text: str, indent: str = "  ") -> list[str]:
    """``# AC-n: <the criterion>`` above a scenario, wrapped; read back by the sync."""
    return comment_lines(f"{ac}: {one_line(text)}", indent)


def left_out_lines(ac: str, answer: Automate, text: str) -> list[str]:
    """The header's note of a criterion gate 1 left out."""
    return comment_lines(f"Not automated ({answer.value}): {ac}: {one_line(text)}", indent="")


def comment_lines(text: str, indent: str = "  ") -> list[str]:
    """``text`` as ``# `` comment lines of at most ``COMMENT_WIDTH``, continued with ``#   ``."""
    width = COMMENT_WIDTH - len(indent) - 4
    wrapped = textwrap.wrap(text, width, break_long_words=False, break_on_hyphens=False) or [""]
    return [f"{indent}# {wrapped[0]}", *(f"{indent}#   {line}" for line in wrapped[1:])]


@dataclass(frozen=True)
class DraftCheck:
    problems: tuple[str, ...]
    """What breaks the draft's rules; empty when it holds."""
    report: CompilationReport
    """The draft compiled as it would be in the project."""

    @property
    def ok(self) -> bool:
        return not self.problems


def check_draft(
    story: Story,
    text: str,
    drafted: Iterable[str],
    registry: StepRegistry,
    *,
    path: PurePosixPath,
    base: PurePosixPath,
    exact: bool = True,
) -> DraftCheck:
    """Mechanical checks before writing: the file parses and validates, every criterion drafted
    has exactly one scenario (at least one when not ``exact``: a synced file may hold more),
    there are no duplicate names and no tag of another story."""
    document = ScenarioDocument(
        path=path,
        format=ScenarioFormat.GHERKIN,
        content=text,
        content_hash=content_hash(text.encode()),
    )
    parsed = parse_document(document)
    report = compile_documents([parsed], registry, base=base)
    problems = [
        f"line {issue.line}: {issue.message}" if issue.line else issue.message
        for issue in validate_result(parsed)
        if issue.severity is IssueSeverity.ERROR
    ]
    if parsed.feature is None:
        return DraftCheck(tuple(problems) or ("the draft has no Feature",), report)

    seen: dict[str, int] = {}
    names: set[str] = set()
    tag = re.compile(r"^([A-Z][A-Z0-9]+-[0-9]+)(?::(AC-[0-9]+))?$")
    for scenario in parsed.feature.scenarios:
        if scenario.name in names:
            problems.append(f"two scenarios are named {scenario.name!r}")
        names.add(scenario.name)
        for value in scenario.tags:
            match = tag.fullmatch(value.removeprefix("@"))
            if match is None:
                continue
            if match.group(1) != story.key:
                problems.append(
                    f"scenario {scenario.name!r} names another story ({match.group(1)})"
                )
            elif match.group(2):
                seen[match.group(2)] = seen.get(match.group(2), 0) + 1
    for ac in drafted:
        if exact and seen.get(ac, 0) != 1:
            problems.append(f"{ac} has {seen.get(ac, 0)} scenarios, not one")
        elif not seen.get(ac):
            problems.append(f"{ac} has no scenario")
    return DraftCheck(tuple(problems), report)
