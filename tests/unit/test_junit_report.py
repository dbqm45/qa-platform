"""JUnit XML of a run (qa_reporting.junit), as CI tools and DI Definition read it."""

import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from qa_reporting.junit import SuiteInput, render_junit
from qa_schemas.enums import ExecutionMode, ExecutionStatus, FailureClassification, TestCategory
from qa_schemas.execution import TestExecution
from qa_schemas.results import ExecutionReport, Failure, StepResult, TestResult
from qa_schemas.specification import TestSpecification

ROOT = Path(__file__).parents[2]
T0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
S = ExecutionStatus
BUG = FailureClassification.APPLICATION_BUG


def _spec(
    *cases: tuple[str, str], tags: tuple[str, ...] = (), feature: str = "PAY-124 Retry"
) -> TestSpecification:
    base = TestSpecification.model_validate_json(
        (ROOT / "tests/fixtures/login/login.spec.json").read_text()
    )
    template = base.test_cases[0]
    test_cases = tuple(template.model_copy(update={"id": i, "name": n}) for i, n in cases)
    return base.model_copy(
        update={
            "id": cases[0][0],
            "test_cases": test_cases,
            "source": base.source.model_copy(update={"feature": feature}),
            "metadata": base.metadata.model_copy(update={"tags": tags}),
        }
    )


def _report(status: S, *results: TestResult, **fields: Any) -> ExecutionReport:
    execution = TestExecution(
        id="20261214-090000-abcdef", project_id="shop", specification_id="retry.a",
        plan_id="retry.a.be.qa", mode=ExecutionMode.BE, category=TestCategory.FUNCTIONAL,
        environment="qa", status=status, created_at=T0, started_at=T0,
        finished_at=T0 + timedelta(seconds=3),
    )  # fmt: skip
    return ExecutionReport(execution=execution, results=results, **fields)


def _result(case: str, status: S, ms: int = 1250, **fields: Any) -> TestResult:
    return TestResult(test_case_id=case, name=case, status=status, duration_ms=ms, steps_total=2,
                      **fields)  # fmt: skip


def _render(*suites: SuiteInput, **kwargs: Any) -> tuple[str, ET.Element]:
    xml = render_junit(suites, name="scenarios/retry.feature", now=T0, **kwargs)
    return xml, ET.fromstring(xml.encode())


def test_outcomes_and_counts() -> None:
    failure = Failure(classification=BUG, message='expected <Sent>\nfound "Failed"', step_index=1)
    step = StepResult(index=1, keyword="Then", text='the page shows "Sent"', line=9,
                      status=S.FAILED, duration_ms=5)  # fmt: skip
    spec = _spec(("retry.a", "PAY-124/AC-1 Retry"), ("retry.b", "Retry twice"),
                 ("retry.c", "Retry offline"), ("retry.d", "Retry later"),
                 tags=("PAY-124", "PAY-124:AC-2", "smoke"))  # fmt: skip
    report = _report(
        S.FAILED,
        _result("retry.a", S.PASSED),
        _result("retry.b", S.FAILED, steps=(step,), failure=failure),
        _result("retry.c", S.ERROR, 10, failure=Failure(
            classification=FailureClassification.ENVIRONMENT_ERROR, message="connection refused")),
        _result("retry.d", S.CANCELLED, 0, notes=("cancelled after the first failure",)),
        tags=("PAY-124", "PAY-124:AC-2", "smoke"),
    )  # fmt: skip

    xml, root = _render(SuiteInput(spec, report=report))

    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<testsuites ')
    assert root.attrib == {
        "name": "scenarios/retry.feature", "tests": "4", "failures": "1", "errors": "1",
        "skipped": "1", "time": "2.510", "timestamp": "2026-12-14T09:00:00",
    }  # fmt: skip
    (suite,) = root
    assert suite.attrib["name"] == "PAY-124 Retry"
    assert suite.attrib["file"] == "scenarios/login.feature"
    passed, failed, errored, cancelled = suite.findall("testcase")
    assert passed.attrib["classname"] == "PAY-124 Retry"
    assert passed.attrib["name"] == "PAY-124/AC-1 Retry [PAY-124/AC-2]"
    assert passed.attrib["time"] == "1.250"
    assert [c.tag for c in passed] == ["properties"]
    properties = [(p.attrib["name"], p.attrib["value"]) for p in passed.iter("property")]
    assert properties == [("tag", "PAY-124"), ("tag", "PAY-124:AC-2"), ("tag", "smoke"),
                          ("execution_id", "20261214-090000-abcdef")]  # fmt: skip

    (fail,) = failed.findall("failure")
    assert fail.attrib["message"] == 'expected <Sent> found "Failed"'
    assert fail.text == (
        'expected <Sent>\nfound "Failed"\nat step 2, line 9: Then the page shows "Sent"\n'
        "classification: application_bug"
    )
    assert errored.find("error") is not None
    assert errored.find("error").attrib["message"] == "connection refused"  # type: ignore[union-attr]
    skipped = cancelled.find("skipped")
    assert skipped is not None and skipped.attrib["message"] == "cancelled after the first failure"


def test_not_executed_specification_is_skipped_with_the_reason() -> None:
    spec = _spec(("draft.a", "Draft"), tags=("PAY-125:AC-3",))
    reason = "not executed (blocked): 1 step(s) cannot be resolved"

    _, root = _render(SuiteInput(spec, problem=reason))

    (case,) = root.iter("testcase")
    assert case.attrib["name"] == "Draft [PAY-125/AC-3]"
    skipped = case.find("skipped")
    assert skipped is not None and skipped.attrib["message"] == reason
    assert root.attrib["skipped"] == "1" and root.attrib["tests"] == "1"


def test_a_case_without_a_result_shows_the_execution_failure() -> None:
    spec = _spec(("retry.a", "Retry"))
    failure = Failure(classification=FailureClassification.ENVIRONMENT_ERROR, message="no browser")

    _, root = _render(SuiteInput(spec, report=_report(S.ERROR, failure=failure)))

    (case,) = root.iter("testcase")
    error = case.find("error")
    assert error is not None and error.attrib["message"] == "no browser"
    assert root.attrib["errors"] == "1"


def test_validation_problems_are_an_errored_case_and_never_an_empty_green_run() -> None:
    _, root = _render(problems=["scenarios/retry.feature:2: scenario has no steps"])
    (case,) = root.iter("testcase")
    assert case.attrib["name"] == "the scenario file is valid"
    assert case.find("error").text == "scenarios/retry.feature:2: scenario has no steps"  # type: ignore[union-attr]

    _, empty = _render()
    assert [s.tag for s in empty] == ["testsuite"] and empty.attrib["tests"] == "0"


def test_text_is_escaped_and_attributes_never_hold_raw_markup() -> None:
    spec = _spec(("x.a", 'Ends with "quote" > & <tag>\x01'), feature='F <1> & "2"')
    failure = Failure(classification=BUG, message="a\x00b ]]> </failure> <x>")
    report = _report(S.FAILED, _result("x.a", S.FAILED, failure=failure))

    xml, root = _render(SuiteInput(spec, report=report))

    (case,) = root.iter("testcase")
    assert case.attrib["name"] == 'Ends with "quote" > & <tag>'
    assert case.attrib["classname"] == 'F <1> & "2"'
    assert case.find("failure").text.startswith("ab ]]> </failure> <x>")  # type: ignore[union-attr]
    # DI Definition reads attributes with /<testcase\b([^>]*?)(\/>|>…)/: no raw ">" may be inside.
    for tag in re.findall(r"<(?:testsuites?|testcase|failure|error|skipped|property)\b[^>]*>", xml):
        assert tag.count('"') % 2 == 0, tag
        assert "<" not in tag[1:], tag


def test_long_messages_are_cut_in_the_attribute_only() -> None:
    message = "word " * 200
    failure = Failure(classification=BUG, message=message)
    report = _report(S.FAILED, _result("x.a", S.FAILED, failure=failure))

    _, root = _render(SuiteInput(_spec(("x.a", "Long")), report=report))

    element = next(root.iter("failure"))
    assert len(element.attrib["message"]) == 300 and element.attrib["message"].endswith("…")
    assert element.text is not None and element.text.startswith(message)
