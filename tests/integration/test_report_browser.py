"""report.html in a real browser (TASK-059, step 9 of the suite's redesign).

Opened from disk like a person opens it: nothing may be fetched from the network, Inter comes
from the file itself, nothing scrolls sideways on a phone, and axe-core (WCAG 2.0-2.2 A and AA)
finds no serious or critical problem. With ``QA_REPORT_SCREENSHOTS=<dir>`` the pages are saved
there as PNG files (CI uploads them).
"""

import os
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import pytest
from axe_playwright_python.sync_playwright import Axe

from qa_reporting.html import write_html_report
from qa_schemas.enums import ExecutionMode, ExecutionStatus, FailureClassification, TestCategory
from qa_schemas.evidence import EvidenceReference
from qa_schemas.execution import TestExecution
from qa_schemas.results import ExecutionReport, Failure, StepResult, TestResult
from qa_schemas.specification import TestSpecification

if TYPE_CHECKING:
    from playwright.sync_api import ConsoleMessage, Error, Request

ROOT = Path(__file__).parents[2]
T0 = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
S = ExecutionStatus
VIEWPORTS = {"desktop": (1280, 900), "phone": (390, 844)}
AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22a", "wcag22aa"]


def _step(index: int, keyword: str, text: str, status: S = S.PASSED) -> StepResult:
    return StepResult(index=index, keyword=keyword, text=text, line=8 + index, status=status,
                      duration_ms=40 + 30 * index)  # fmt: skip


def _report(status: S) -> ExecutionReport:
    passed = TestResult(
        test_case_id="invoice.monthly", name="Monthly invoice for a subscriber", status=S.PASSED,
        duration_ms=1200, steps_total=2,
        steps=(_step(0, "Given", "a subscriber with 3 sessions"),
               _step(1, "Then", "the invoice lists 3 sessions")),
    )  # fmt: skip
    failed = TestResult(
        test_case_id="invoice.roaming", name="Invoice for a roaming session", status=S.FAILED,
        duration_ms=3100, steps_total=4,
        steps=(_step(0, "Given", "a completed session of 18.4 kWh at partner “Ionity”"),
               _step(1, "When", "the invoice is requested for the session"),
               _step(2, "Then", "the invoice total is PLN 42.10", S.FAILED)),
        failure=Failure(classification=FailureClassification.TEST_DATA_ERROR, step_index=2,
                        message="expected total = 42.10 PLN, received total = 0.00 PLN",
                        error_type="StepFailure"),
        evidence=(EvidenceReference(kind="screenshot", description="page at the end",
                                    path=PurePosixPath("invoice.roaming/screenshot.png")),
                  EvidenceReference(kind="http-exchange", description="4 requests",
                                    path=PurePosixPath("invoice.roaming/http.json"))),
        notes=("playwright: the trace could not be saved",),
    )  # fmt: skip
    results = (passed,) if status is S.PASSED else (passed, failed)
    return ExecutionReport(
        execution=TestExecution(
            id="20261212-090000-a1b2c3", project_id="shop", specification_id="invoice",
            plan_id="invoice.full.test", mode=ExecutionMode.FULL, category=TestCategory.FUNCTIONAL,
            environment="test", status=status, created_at=T0, started_at=T0,
            finished_at=T0 + timedelta(seconds=192),
        ),
        results=results,
        cleanup_errors=() if status is S.PASSED else ("api: the test order could not be deleted",),
    )  # fmt: skip


def _spec() -> TestSpecification:
    return TestSpecification.model_validate_json(
        (ROOT / "tests/fixtures/login/login.spec.json").read_text()
    )


def _outside(request: "Request", found: list[str]) -> None:
    if not request.url.startswith(("file:", "data:")):
        found.append(request.url)


def _page_error(error: "Error", found: list[str]) -> None:
    found.append(str(error))


def _console_error(message: "ConsoleMessage", found: list[str]) -> None:
    if message.type == "error":
        found.append(message.text)


@pytest.mark.parametrize("status", [S.FAILED, S.PASSED])
def test_report_in_a_browser(browser_config: dict[str, Any], tmp_path: Path, status: S) -> None:
    from playwright.sync_api import sync_playwright

    path = write_html_report(_report(status), tmp_path, _spec())
    shots = os.environ.get("QA_REPORT_SCREENSHOTS")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**browser_config)
        try:
            # A real screenshot as the evidence the report shows.
            evidence = tmp_path / "invoice.roaming"
            evidence.mkdir()
            page = browser.new_page(viewport={"width": 640, "height": 360})
            page.set_content("<h1>Invoice s-88213</h1><p>Total: 0.00 PLN</p>")
            page.screenshot(path=str(evidence / "screenshot.png"))
            page.close()

            for name, (width, height) in VIEWPORTS.items():
                page = browser.new_page(viewport={"width": width, "height": height})
                outside: list[str] = []
                errors: list[str] = []
                page.on("request", partial(_outside, found=outside))
                page.on("pageerror", partial(_page_error, found=errors))
                page.on("console", partial(_console_error, found=errors))
                page.goto(path.as_uri())
                page.evaluate("document.fonts.ready")

                assert outside == [], f"{name}: fetched from the network: {outside}"
                assert errors == [], f"{name}: {errors}"
                assert page.evaluate("document.documentElement.lang") == "en"
                assert page.evaluate(
                    "[...document.fonts].some(f => f.family.replaceAll('\"', '') === 'Inter'"
                    " && f.status === 'loaded')"
                ), f"{name}: Inter did not load from the file"
                family = page.evaluate("getComputedStyle(document.body).fontFamily")
                assert family.startswith("Inter"), family
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
                ), f"{name}: the page scrolls sideways"
                if status is S.FAILED:
                    assert page.evaluate("document.querySelector('img.qa-shot').naturalWidth"), (
                        f"{name}: the screenshot did not load"
                    )

                result = Axe().run(page, options={"runOnly": {"type": "tag", "values": AXE_TAGS}})
                bad = [
                    f"{v['id']} ({v['impact']}): {v['help']} -- "
                    + "; ".join(n["target"][0] for n in v["nodes"])
                    for v in result.response["violations"]
                    if v["impact"] in ("serious", "critical")
                ]
                assert bad == [], f"{name}: axe-core: {bad}"

                if shots:
                    Path(shots).mkdir(parents=True, exist_ok=True)
                    page.screenshot(
                        path=str(Path(shots) / f"report-{status.value}-{name}.png"),
                        full_page=True,
                    )
                page.close()
        finally:
            browser.close()
