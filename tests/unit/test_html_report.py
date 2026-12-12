"""HTML report (TASK-059)."""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

import pytest

from qa_reporting import html
from qa_reporting.html import REPORT_FILENAME, render_html, write_html_report
from qa_schemas.enums import ExecutionMode, ExecutionStatus, FailureClassification, TestCategory
from qa_schemas.evidence import EvidenceReference
from qa_schemas.execution import TestExecution
from qa_schemas.results import ExecutionReport, Failure, StepResult, TestResult
from qa_schemas.specification import TestSpecification

ROOT = Path(__file__).parents[2]
T0 = datetime(2026, 11, 21, 9, 0, tzinfo=UTC)
S = ExecutionStatus


def _step(index: int, text: str, status: S = S.PASSED) -> StepResult:
    return StepResult(index=index, keyword="When", text=text, line=5 + index, action="ui.click",
                      status=status, duration_ms=120)  # fmt: skip


def _report(**changes: object) -> ExecutionReport:
    passed = TestResult(
        test_case_id="login.ok", name="Successful login", status=S.PASSED,
        duration_ms=1500, steps=(_step(0, 'the user clicks "Log in"'),), steps_total=1,
        evidence=(EvidenceReference(kind="page-info", path=PurePosixPath("login.ok/page.json")),),
    )  # fmt: skip
    failed = TestResult(
        test_case_id="login.bad", name="Wrong <password>", status=S.FAILED, duration_ms=3200,
        steps=(_step(0, "a"), _step(1, "b", S.FAILED)), steps_total=4,
        failure=Failure(classification=FailureClassification.APPLICATION_BUG,
                        message="the page does not show 'Welcome' <script>", step_index=1,
                        error_type="StepFailure"),
        evidence=(EvidenceReference(kind="screenshot", description="page at the end",
                                    path=PurePosixPath("login.bad/screenshot.png")),),
        notes=("playwright: evidence collection failed: x",),
    )  # fmt: skip
    data = {
        "execution": TestExecution(
            id="20261121-090000-abcdef",
            project_id="shop",
            specification_id="login.ok",
            plan_id="login.ok.fe.local",
            mode=ExecutionMode.FE,
            category=TestCategory.FUNCTIONAL,
            environment="local",
            status=S.FAILED,
            created_at=T0,
            started_at=T0,
            finished_at=T0 + timedelta(seconds=4.7),
        ),
        "results": (passed, failed),
    } | changes
    return ExecutionReport.model_validate(data)


def _spec() -> TestSpecification:
    return TestSpecification.model_validate_json(
        (ROOT / "tests/fixtures/login/login.spec.json").read_text()
    )


def test_summary() -> None:
    page = render_html(_report(), _spec())

    assert "<title>login.successful-login — failed</title>" in page
    assert "20261121-090000-abcdef · fe / functional · local" in page
    assert re.search(r"<h1 class=dis-h1>login.successful-login</h1><span class='dis-pill "
                     r"dis-pill--problem'><svg[^>]*>.*?</svg>Failed</span>", page)  # fmt: skip
    assert "Login — Successful login" in page and "scenarios/login.feature:7" in page
    assert "4.7 s" in page
    stats = re.findall(
        r"dis-stat__label>(\w[\w ]*)</span><span class=dis-stat__value>([^<]+)<", page
    )
    assert stats == [("Test cases", "2"), ("Passed", "1"), ("Failed", "1"), ("Duration", "4.7 s")]


def test_cases_steps_and_failures() -> None:
    page = render_html(_report())

    assert "<h2>Successful login</h2>" in page
    assert "the user clicks &quot;Log in&quot;" in page
    assert "line 6" in page and "120 ms" in page
    assert "2 steps not run" in page
    # The failure sits in the step that failed, under its text.
    step = re.search(r"<li class='qa-step qa-step--problem'>.*?</li>", page)
    assert step is not None
    assert "<strong>When</strong> b" in step.group() and "Application bug in step 2" in step.group()
    assert "(StepFailure)" in step.group()
    assert "Note: playwright: evidence collection failed: x" in page


def test_evidence_links_are_relative() -> None:
    page = render_html(_report())
    assert "<img class=qa-shot src='login.bad/screenshot.png'" in page
    assert "<a href='login.ok/page.json'>page-info</a>" in page


def test_everything_is_escaped() -> None:
    page = render_html(_report())
    assert "<script>" not in page
    assert "&lt;script&gt;" in page
    assert "Wrong &lt;password&gt;" in page


def test_self_contained() -> None:
    page = render_html(_report())
    assert "<script" not in page
    assert not re.search(r"(src|href)=['\"]?(https?:)?//", page)
    assert "<style>" in page


def test_execution_failure_and_cleanup_errors() -> None:
    failure = Failure(classification=FailureClassification.ENVIRONMENT_ERROR,
                      message="playwright could not be prepared")  # fmt: skip
    page = render_html(_report(failure=failure, cleanup_errors=("playwright: boom",)))
    assert "The execution could not run" in page
    assert "playwright could not be prepared" in page
    assert "Cleanup problems" in page and "playwright: boom" in page


def test_without_specification() -> None:
    page = render_html(_report())
    assert "<title>login.ok — failed</title>" in page
    assert "Scenario</dt>" not in page


def test_write_next_to_the_evidence(tmp_path: Path) -> None:
    path = write_html_report(_report(), tmp_path)
    assert path == tmp_path / REPORT_FILENAME
    assert path.read_text(encoding="utf-8").startswith("<!doctype html>")


def test_report_can_be_regenerated_from_results_json(tmp_path: Path) -> None:
    report = _report()
    restored = ExecutionReport.model_validate_json(report.model_dump_json())
    assert render_html(restored, _spec()) == render_html(report, _spec())


@pytest.mark.parametrize(
    ("status", "state"),
    [(S.PASSED, "ok"), (S.FAILED, "problem"), (S.ERROR, "waiting"), (S.CANCELLED, "neutral")],
)
def test_every_status_is_a_pill_with_its_icon(status: S, state: str) -> None:
    pill = html._pill(status)
    icon = (html.DESIGN / "icons" / f"{state}.svg").read_text().strip()
    paths = re.findall(r"<path [^>]*/>", icon)
    assert pill.startswith(f"<span class='dis-pill dis-pill--{state}'><svg ")
    assert paths and all(p in pill for p in paths)
    assert "aria-hidden='true'" in pill and pill.endswith(f"{status.value.capitalize()}</span>")


@pytest.mark.parametrize("classification", list(FailureClassification))
def test_likely_cause_for_every_classification(classification: FailureClassification) -> None:
    failure = Failure(classification=classification, message="m", step_index=1)
    page = render_html(_report(results=(_report().results[0], _failed(failure))))
    title, text = html.CAUSE[classification]
    assert f"<h2 class=qa-cause__title>{title}</h2>" in page
    assert f"<p class=qa-cause__text>{text}</p>" in page
    assert "<li class=dis-tag>login.bad</li>" in page


def test_one_cause_card_per_kind_and_the_whole_run() -> None:
    bug = Failure(classification=FailureClassification.APPLICATION_BUG, message="m", step_index=1)
    env = Failure(classification=FailureClassification.ENVIRONMENT_ERROR, message="no browser")
    page = render_html(_report(failure=env, results=(_failed(bug), _failed(bug, "login.other"))))
    assert page.count("class=qa-cause>") == 2
    assert "<li class=dis-tag>login.bad</li><li class=dis-tag>login.other</li>" in page
    assert "<li class=dis-tag>the whole run</li>" in page


def test_a_passed_run_has_no_cause() -> None:
    page = render_html(_report(results=(_report().results[0],)))
    assert "qa-cause" not in page.split("</style>")[1]


def test_the_suite_look_is_inside_the_file() -> None:
    page = render_html(_report())
    style = page.split("<style>")[1].split("</style>")[0]
    assert (html.DESIGN / "tokens.css").read_text() in style
    assert (html.DESIGN / "components.css").read_text() in style
    assert style.count("src:url(data:font/woff2;base64,") == 2
    assert "prefers-color-scheme" not in page
    assert "<body class=dis-app>" in page
    assert "DI Quality · run report" in page and "<circle " in page  # the mark, inline


def test_report_css_uses_only_tokens() -> None:
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", html._CSS)
    used = set(re.findall(r"var\((--[a-z0-9-]+)\)", html._CSS))
    defined = set(re.findall(r"(--[a-z0-9-]+):", (html.DESIGN / "tokens.css").read_text()))
    assert used and used <= defined


def test_errors_are_counted_on_their_own() -> None:
    error = Failure(classification=FailureClassification.TEST_IMPLEMENTATION_ERROR, message="x")
    page = render_html(_report(results=(_failed(error, status=S.ERROR),)))
    assert "dis-stat__label>Errors</span><span class=dis-stat__value>1<" in page
    assert "class='qa-failure qa-failure--waiting'" in page


def _failed(failure: Failure, case: str = "login.bad", status: S = S.FAILED) -> TestResult:
    return TestResult(
        test_case_id=case, name="Wrong password", status=status, duration_ms=10,
        steps=(_step(0, "a"), _step(1, "b", status)), steps_total=2, failure=failure,
    )  # fmt: skip


def test_every_classification_has_a_cause() -> None:
    assert set(html.CAUSE) == set(FailureClassification)


@pytest.mark.parametrize(
    ("seconds", "shown"), [(4.7, "4.7 s"), (59.94, "59.9 s"), (192, "3 m 12 s")]
)
def test_duration(seconds: float, shown: str) -> None:
    assert html._duration(T0, T0 + timedelta(seconds=seconds)) == shown
