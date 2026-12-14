"""Bring an existing ``<KEY>.feature`` in step with a changed story (``qa scenario draft``).

docs/plan-scenario-draft.pl.md, step D4. Every scenario tagged ``@KEY:AC-n`` is
compared with the story by the criterion's text in the comment above it (the
``# AC-n: ...`` line ``draft`` writes), never by its steps:

- KEEP: the criterion is as the comment says; nothing changes.
- RENUMBER: the same text now has another id; tag, name and comment follow it.
- REVIEW: the criterion with that id says something else now; the comment gets
  the new text and a ``# REVIEW`` line with the old one, for a person to check
  the steps (the sync never rewrites a step).
- OBSOLETE: the criterion is gone; the scenario gets the tag ``@obsolete`` and a
  dated comment, and the next sync deletes it (DELETE).
- ADD: a criterion no scenario covers; gate 1 asks whether to automate it.

The header's ``# Not automated (...)`` notes follow their criteria the same way
(renumbered, updated, or removed with them). Everything else in the file (other
scenarios, steps, comments, tags) is left as it is. Pure: the caller asks the
person and writes the file.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from qa_core.scenarios.drafting import (
    Automate,
    DraftScenario,
    comment_lines,
    criterion_comment,
    left_out_lines,
    one_line,
    scenario_lines,
)
from qa_schemas.story import AcceptanceCriterion, Story

OBSOLETE_TAG = "obsolete"
_SCENARIO = re.compile(r"^\s*(?:Scenario|Scenario Outline|Scenario Template|Example)\s*:\s*(.*)$")
_SECTION_END = re.compile(r"^\s*(?:Rule|Background|Feature)\s*:")
_FEATURE = re.compile(r"^\s*Feature\s*:")
_AC_COMMENT = re.compile(r"^\s*#\s(AC-[0-9]+):\s(.*)$")
_LEFT_OUT = re.compile(r"^#\sNot automated \((no|later)\):\s(AC-[0-9]+):\s(.*)$")
_CONTINUATION = re.compile(r"^\s*#\s{3}(\S.*)$")
_REVIEW = re.compile(r"^\s*#\sREVIEW\b")


class Decision(StrEnum):
    KEEP = "keep"
    RENUMBER = "renumber"
    REVIEW = "review"
    OBSOLETE = "obsolete"
    DELETE = "delete"
    ADD = "add"


@dataclass(frozen=True)
class Edit:
    """Lines ``start`` to ``end`` (0-based, end excluded) become ``lines``; start == end inserts."""

    start: int
    end: int
    lines: tuple[str, ...]


@dataclass(frozen=True)
class SyncItem:
    decision: Decision
    ac: str
    """The criterion in the story now (ADD, KEEP, RENUMBER, REVIEW) or the one that was."""
    subject: str
    """The scenario's name, or ``header note`` for a ``# Not automated`` line."""
    detail: str
    """One line for the person: what changes and why."""
    edits: tuple[Edit, ...] = ()
    criterion: AcceptanceCriterion | None = None
    """ADD only: the criterion to draft or to note."""

    @property
    def changes(self) -> bool:
        return self.decision is not Decision.KEEP


@dataclass(frozen=True)
class SyncPlan:
    items: tuple[SyncItem, ...]
    lines: tuple[str, ...] = field(repr=False)
    """The file as read, one entry per line without its end."""

    @property
    def changes(self) -> tuple[SyncItem, ...]:
        return tuple(item for item in self.items if item.changes)


@dataclass(frozen=True)
class _Scenario:
    head: int
    """First comment or tag line above ``Scenario:``."""
    line: int
    """The ``Scenario:`` line."""
    end: int
    """First line after the block (the next head, section or the file's end)."""
    name: str
    ac: str
    tag_line: int
    comment: tuple[int, int] | None
    comment_text: str | None
    obsolete: bool
    review: bool
    indent: str


@dataclass(frozen=True)
class _Note:
    start: int
    end: int
    answer: Automate
    ac: str
    text: str


def plan_sync(story: Story, text: str, *, today: str) -> SyncPlan:
    """What changes in the file ``text`` for ``story`` as it is now. ``today`` is ``YYYY-MM-DD``."""
    lines = tuple(text.splitlines())
    scenarios = _scenarios(lines, story.key)
    notes = _notes(lines)
    criteria = {criterion.id: criterion for criterion in story.criteria}
    by_text: dict[str, list[str]] = {}
    for criterion in story.criteria:
        by_text.setdefault(one_line(criterion.text), []).append(criterion.id)

    def exact(ac: str, written: str | None) -> str | None:
        """The criterion the written text is now: its own id first, else the only other one."""
        if written is None:
            return None
        if ac in criteria and one_line(criteria[ac].text) == written:
            return ac
        ids = by_text.get(written, [])
        return ids[0] if len(ids) == 1 else None

    live = [s for s in scenarios if not s.obsolete]
    matched = {id(s): exact(s.ac, s.comment_text) for s in live}
    noted = {id(n): exact(n.ac, n.text) for n in notes}
    claimed = {ac for ac in [*matched.values(), *noted.values()] if ac is not None}

    items: list[SyncItem] = []
    covered: set[str] = set()
    for scenario in scenarios:
        if scenario.obsolete:
            items.append(_delete(scenario, lines))
            continue
        target = matched[id(scenario)]
        if target == scenario.ac:
            covered.add(target)
            items.append(
                SyncItem(
                    Decision.KEEP,
                    target,
                    scenario.name,
                    "unchanged" + (", still to review" if scenario.review else ""),
                )
            )
        elif target is not None:
            covered.add(target)
            items.append(_renumber(story, scenario, criteria[target], lines))
        elif scenario.ac in criteria and (
            scenario.comment_text is None or scenario.ac not in claimed
        ):
            covered.add(scenario.ac)
            items.append(_review(scenario, criteria[scenario.ac], today))
        else:
            items.append(_obsolete(story, scenario, lines, today))

    for note in notes:
        target = noted[id(note)]
        subject = "header note"
        if target == note.ac:
            covered.add(target)
            items.append(SyncItem(Decision.KEEP, target, subject, f"not automated ({note.answer})"))
        elif target is not None or (note.ac in criteria and note.ac not in claimed):
            ac = target or note.ac
            covered.add(ac)
            renumbered = target is not None
            items.append(
                SyncItem(
                    Decision.RENUMBER if renumbered else Decision.REVIEW,
                    ac,
                    subject,
                    (f"{note.ac} is now {ac}" if renumbered else f"{ac} changed")
                    + f"; it stays not automated ({note.answer})",
                    (
                        Edit(
                            note.start,
                            note.end,
                            tuple(left_out_lines(ac, note.answer, criteria[ac].text)),
                        ),
                    ),
                )
            )
        else:
            items.append(
                SyncItem(
                    Decision.DELETE,
                    note.ac,
                    subject,
                    f"{note.ac} is no longer a criterion; its note goes",
                    (Edit(note.start, note.end, ()),),
                )
            )

    for criterion in story.criteria:
        if criterion.id not in covered:
            items.append(
                SyncItem(
                    Decision.ADD,
                    criterion.id,
                    criterion.id,
                    "a new criterion without a scenario",
                    criterion=criterion,
                )
            )
    return SyncPlan(tuple(items), lines)


def apply_sync(
    story: Story,
    plan: SyncPlan,
    accepted: Iterable[SyncItem],
    added: Mapping[str, tuple[Automate, DraftScenario | None]],
) -> str:
    """The file with the accepted items' edits and the answered additions.

    ``added`` maps an ADD item's criterion to gate 1's answer and, for ``yes``, its
    draft: a draft goes at the end of the file, any other answer is a header note.
    """
    lines = list(plan.lines)
    edits = [edit for item in accepted for edit in item.edits]
    feature = _feature_head(plan.lines)
    notes: list[str] = []
    appended: list[str] = []
    for item in plan.items:
        if item.decision is not Decision.ADD or item.ac not in added:
            continue
        answer, draft = added[item.ac]
        if answer is Automate.YES and draft is not None:
            appended += ["", *scenario_lines(story, draft)]
        elif item.criterion is not None:
            notes += left_out_lines(item.ac, answer, item.criterion.text)
    if notes and feature is not None:
        edits.append(Edit(feature, feature, tuple(notes)))
    for edit in sorted(edits, key=lambda e: (e.start, e.end), reverse=True):
        lines[edit.start : edit.end] = edit.lines
    while lines and not lines[-1].strip():
        lines.pop()
    lines += appended
    return "\n".join(lines) + "\n"


def _scenarios(lines: Sequence[str], key: str) -> list[_Scenario]:
    tag = re.compile(rf"(?<!\S)@{re.escape(key)}:(AC-[0-9]+)(?!\S)")
    starts = [
        (index, match.group(1).strip())
        for index, text in enumerate(lines)
        if (match := _SCENARIO.match(text))
    ]
    heads = [_head(lines, index) for index, _ in starts]
    found: list[_Scenario] = []
    for number, (line, name) in enumerate(starts):
        head = heads[number]
        end = heads[number + 1] if number + 1 < len(heads) else len(lines)
        for index in range(line + 1, end):
            if _SECTION_END.match(lines[index]):
                end = index
                break
        ac, tag_line, obsolete = None, -1, False
        for index in range(head, line):
            stripped = lines[index].strip()
            if not stripped.startswith("@"):
                continue
            if ac is None and (match := tag.search(stripped)):
                ac, tag_line = match.group(1), index
            obsolete = obsolete or f"@{OBSOLETE_TAG}" in stripped.split()
        if ac is None:
            continue  # not one of this story's criteria: left as it is
        comment, comment_text = _ac_comment(lines, head, line)
        found.append(
            _Scenario(
                head=head,
                line=line,
                end=end,
                name=name,
                ac=ac,
                tag_line=tag_line,
                comment=comment,
                comment_text=comment_text,
                obsolete=obsolete,
                review=any(_REVIEW.match(lines[index]) for index in range(head, line)),
                indent=lines[line][: len(lines[line]) - len(lines[line].lstrip())],
            )
        )
    return found


def _head(lines: Sequence[str], line: int) -> int:
    head = line
    while head > 0 and lines[head - 1].strip().startswith(("@", "#")):
        head -= 1
    return head


def _ac_comment(
    lines: Sequence[str], head: int, line: int
) -> tuple[tuple[int, int] | None, str | None]:
    for index in range(head, line):
        if match := _AC_COMMENT.match(lines[index]):
            parts = [match.group(2).strip()]
            end = index + 1
            while end < line and (more := _CONTINUATION.match(lines[end])):
                parts.append(more.group(1).strip())
                end += 1
            return (index, end), one_line(" ".join(parts))
    return None, None


def _notes(lines: Sequence[str]) -> list[_Note]:
    feature = _feature_head(lines)
    found: list[_Note] = []
    index = 0
    while index < (feature if feature is not None else 0):
        match = _LEFT_OUT.match(lines[index])
        if match is None:
            index += 1
            continue
        parts = [match.group(3).strip()]
        end = index + 1
        while end < len(lines) and (more := _CONTINUATION.match(lines[end])):
            parts.append(more.group(1).strip())
            end += 1
        found.append(
            _Note(index, end, Automate(match.group(1)), match.group(2), one_line(" ".join(parts)))
        )
        index = end
    return found


def _feature_head(lines: Sequence[str]) -> int | None:
    """The first tag line of the Feature (where header notes go), or its keyword line."""
    for index, line in enumerate(lines):
        if _FEATURE.match(line):
            while index > 0 and lines[index - 1].strip().startswith("@"):
                index -= 1
            return index
    return None


def _renumber(
    story: Story, scenario: _Scenario, criterion: AcceptanceCriterion, lines: Sequence[str]
) -> SyncItem:
    old, new = scenario.ac, criterion.id
    edits = [
        Edit(
            scenario.tag_line,
            scenario.tag_line + 1,
            (_swap(lines[scenario.tag_line], f"@{story.key}:{old}", f"@{story.key}:{new}"),),
        ),
        Edit(
            scenario.line,
            scenario.line + 1,
            (_swap(lines[scenario.line], f"{story.key}/{old}", f"{story.key}/{new}"),),
        ),
    ]
    placeholder = f"TODO: the steps of {old}"
    for index in range(scenario.line + 1, scenario.end):
        if lines[index].strip().endswith(placeholder):  # draft's own step for a free-text AC
            edits.append(Edit(index, index + 1, (_swap(lines[index], old, new),)))
    if scenario.comment is not None:
        start, end = scenario.comment
        edits.append(
            Edit(start, end, tuple(criterion_comment(new, criterion.text, scenario.indent)))
        )
    return SyncItem(
        Decision.RENUMBER,
        new,
        scenario.name,
        f"{old} is now {new}: tag, name and comment follow",
        tuple(sorted(edits, key=lambda e: e.start)),
    )


def _swap(line: str, old: str, new: str) -> str:
    return re.sub(rf"(?<![\w-]){re.escape(old)}(?![\w-])", new, line, count=1)


def _review(scenario: _Scenario, criterion: AcceptanceCriterion, today: str) -> SyncItem:
    ac = criterion.id
    said = scenario.comment_text
    note = (
        f"REVIEW ({today}): {ac} changed in DI Definition; it said: {said}"
        if said is not None
        else f"REVIEW ({today}): the scenario had no `# {ac}:` comment; check it against {ac}"
    )
    replacement = (
        *criterion_comment(ac, criterion.text, scenario.indent),
        *comment_lines(note, scenario.indent),
    )
    start, end = (
        scenario.comment if scenario.comment is not None else (scenario.head, scenario.head)
    )
    return SyncItem(
        Decision.REVIEW,
        ac,
        scenario.name,
        f"{ac} changed: new text in the comment, steps to check by a person",
        (Edit(start, end, replacement),),
    )


def _obsolete(story: Story, scenario: _Scenario, lines: Sequence[str], today: str) -> SyncItem:
    tag_line = lines[scenario.tag_line].rstrip() + f" @{OBSOLETE_TAG}"
    comment = comment_lines(
        f"OBSOLETE ({today}): {scenario.ac} is no longer a criterion of {story.key}; "
        "the next sync deletes this scenario.",
        scenario.indent,
    )
    return SyncItem(
        Decision.OBSOLETE,
        scenario.ac,
        scenario.name,
        f"{scenario.ac} is no longer a criterion: tagged @{OBSOLETE_TAG}, deleted next time",
        (
            Edit(scenario.head, scenario.head, tuple(comment)),
            Edit(scenario.tag_line, scenario.tag_line + 1, (tag_line,)),
        ),
    )


def _delete(scenario: _Scenario, lines: Sequence[str]) -> SyncItem:
    start = scenario.head
    if scenario.end == len(lines):
        # the last block: take the blank lines before it too, so none is left at the end
        while start > 0 and not lines[start - 1].strip():
            start -= 1
    return SyncItem(
        Decision.DELETE,
        scenario.ac,
        scenario.name,
        f"tagged @{OBSOLETE_TAG} by an earlier sync: deleted",
        (Edit(start, scenario.end, ()),),
    )
