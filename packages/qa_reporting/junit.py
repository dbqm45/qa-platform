"""JUnit XML of a ``qa test`` run, the report nearly every CI tool and DI Definition read.

One ``<testsuite>`` per specification (scenario), one ``<testcase>`` per test
case. The class is the feature's name and the test case's name is the
scenario's, with the acceptance criteria of its ``@KEY:AC-n`` tags added when
the name does not already say them (``PAY-124/AC-2``), so DI Definition links
the result to the criterion. Tags are also kept as ``tag`` properties.

Outcomes: passed has no child, failed is ``<failure>``, error is ``<error>``
(the test could not be evaluated), cancelled and not executed are
``<skipped>`` with the reason. Text from the application under test (failure
messages) was redacted when the execution finished.

Pure: what was run in, the XML as text out. Attribute values never hold a raw
``<``, ``>``, ``&``, quote or line break, and characters XML 1.0 forbids are dropped.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial

from qa_reporting.traceability import traced_name
from qa_schemas.enums import ExecutionStatus
from qa_schemas.results import ExecutionReport, Failure, TestResult
from qa_schemas.specification import TestSpecification

MAX_MESSAGE = 300
"""``message`` attributes are one line; the full text is the element's content."""

_FORBIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_ATTRIBUTE = str.maketrans(
    {
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "\n": "&#10;",
        "\r": "&#13;",
        "\t": "&#9;",
    }
)
_TEXT = str.maketrans({"&": "&amp;", "<": "&lt;", ">": "&gt;"})


@dataclass(frozen=True)
class SuiteInput:
    """One specification of the run: what it is, and how it ended."""

    specification: TestSpecification
    report: ExecutionReport | None = None
    """None when the specification was not executed."""
    problem: str | None = None
    """Why it was not executed."""


@dataclass(frozen=True)
class _Case:
    name: str
    classname: str
    status: ExecutionStatus | None
    """None: not executed."""
    seconds: float
    message: str = ""
    text: str = ""
    tags: tuple[str, ...] = ()
    execution_id: str | None = None


def render_junit(
    suites: Sequence[SuiteInput],
    *,
    name: str,
    problems: Sequence[str] = (),
    now: datetime | None = None,
) -> str:
    """The JUnit XML document of a run.

    ``problems`` are errors that stopped the scenario file before any
    specification (an invalid file): they become one errored test case, so the
    report never reads as an empty, green run.
    """
    blocks: list[str] = []
    totals = _Counts()
    if problems:
        case = _Case(
            name="the scenario file is valid",
            classname=name,
            status=ExecutionStatus.ERROR,
            seconds=0.0,
            message=f"{len(problems)} problem(s) in {name}",
            text="\n".join(problems),
        )
        blocks.append(_suite(name, name, [case], None, totals))
    for suite in suites:
        spec = suite.specification
        cases = _cases(suite)
        blocks.append(_suite(spec.source.feature, str(spec.source.path), cases, suite, totals))
    if not blocks:  # a reader needs at least one suite
        blocks.append(_suite(name, name, [], None, totals))
    stamp = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")
    head = (
        f'<testsuites name="{_attr(name)}" tests="{totals.tests}" failures="{totals.failures}" '
        f'errors="{totals.errors}" skipped="{totals.skipped}" time="{totals.seconds:.3f}" '
        f'timestamp="{stamp}">'
    )
    declaration = '<?xml version="1.0" encoding="UTF-8"?>\n'
    return declaration + head + "\n" + "".join(blocks) + "</testsuites>\n"


class _Counts:
    def __init__(self) -> None:
        self.tests = self.failures = self.errors = self.skipped = 0
        self.seconds = 0.0

    def add(self, case: _Case) -> None:
        self.tests += 1
        self.seconds += case.seconds
        if case.status is ExecutionStatus.FAILED:
            self.failures += 1
        elif case.status is ExecutionStatus.ERROR:
            self.errors += 1
        elif case.status is not ExecutionStatus.PASSED:
            self.skipped += 1


def _suite(
    name: str, path: str, cases: list[_Case], suite: SuiteInput | None, totals: _Counts
) -> str:
    counts = _Counts()
    for case in cases:
        counts.add(case)
        totals.add(case)
    timestamp = ""
    report = suite.report if suite else None
    if report is not None and report.execution.started_at is not None:
        started = report.execution.started_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")
        timestamp = f' timestamp="{started}"'
    head = (
        f'  <testsuite name="{_attr(name)}" file="{_attr(path)}" tests="{counts.tests}" '
        f'failures="{counts.failures}" errors="{counts.errors}" skipped="{counts.skipped}" '
        f'time="{counts.seconds:.3f}"{timestamp}>\n'
    )
    return head + "".join(_testcase(case, path) for case in cases) + "  </testsuite>\n"


def _cases(suite: SuiteInput) -> list[_Case]:
    spec, report = suite.specification, suite.report
    feature, tags = spec.source.feature, spec.metadata.tags
    execution_id = report.execution.id if report is not None else None
    results = {r.test_case_id: r for r in report.results} if report is not None else {}
    out = []
    for test_case in spec.test_cases:
        name = traced_name(test_case.name, feature, tags)
        case = partial(_Case, name, feature, tags=tags, execution_id=execution_id)
        result = results.get(test_case.id)
        if report is None:
            out.append(case(None, 0.0, suite.problem or "not executed"))
        elif result is None:  # the execution stopped before this case
            failure = report.failure
            if failure is None:
                out.append(case(None, 0.0, "not run"))
            else:
                out.append(case(ExecutionStatus.ERROR, 0.0, failure.message, failure.message))
        elif result.status is ExecutionStatus.PASSED:
            out.append(case(result.status, result.duration_ms / 1000))
        elif result.status is ExecutionStatus.CANCELLED:
            reason = result.notes[0] if result.notes else "cancelled"
            out.append(case(result.status, result.duration_ms / 1000, reason))
        else:
            message = result.failure.message if result.failure else result.status.value
            text = _failure_text(result, result.failure)
            out.append(case(result.status, result.duration_ms / 1000, message, text))
    return out


def _failure_text(result: TestResult, failure: Failure | None) -> str:
    if failure is None:
        return ""
    lines = [failure.message]
    if failure.step_index is not None:
        step = next((s for s in result.steps if s.index == failure.step_index), None)
        if step is not None:
            line = f", line {step.line}" if step.line else ""
            lines.append(f"at step {step.index + 1}{line}: {step.keyword} {step.text}")
    lines.append(f"classification: {failure.classification.value}")
    return "\n".join(lines)


def _testcase(case: _Case, path: str) -> str:
    head = (
        f'    <testcase classname="{_attr(case.classname)}" name="{_attr(case.name)}" '
        f'file="{_attr(path)}" time="{case.seconds:.3f}">\n'
    )
    properties = [f'        <property name="tag" value="{_attr(tag)}"/>\n' for tag in case.tags]
    if case.execution_id:
        properties.append(
            f'        <property name="execution_id" value="{_attr(case.execution_id)}"/>\n'
        )
    body = ""
    if properties:
        body += "      <properties>\n" + "".join(properties) + "      </properties>\n"
    message = _attr(_one_line(case.message))
    if case.status is ExecutionStatus.FAILED:
        body += f'      <failure message="{message}" type="failure">{_text(case.text)}</failure>\n'
    elif case.status is ExecutionStatus.ERROR:
        body += f'      <error message="{message}" type="error">{_text(case.text)}</error>\n'
    elif case.status is not ExecutionStatus.PASSED:
        body += f'      <skipped message="{message}"/>\n'
    return head + body + "    </testcase>\n"


def _one_line(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= MAX_MESSAGE else line[: MAX_MESSAGE - 1] + "…"


def _attr(value: str) -> str:
    return _FORBIDDEN.sub("", value).translate(_ATTRIBUTE)


def _text(value: str) -> str:
    return _FORBIDDEN.sub("", value).translate(_TEXT)
