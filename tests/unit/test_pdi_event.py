"""tests.completed: the suite contract event built from one execution (qa_reporting.pdi_event)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from qa_execution.pdi import ContractViolation, contract_dir, contract_version, validate_event
from qa_reporting.pdi_event import EventContext, EventError, Subject, build_event, outcome
from qa_schemas.enums import ExecutionMode, ExecutionStatus, FailureClassification, TestCategory
from qa_schemas.execution import TestExecution
from qa_schemas.results import ExecutionReport, Failure, Fingerprint, TestResult

ROOT = Path(__file__).parents[2]
T0 = datetime(2026, 12, 1, 10, 28, 10, 400_000, tzinfo=UTC)
S = ExecutionStatus
C = FailureClassification
SHA = "4f2c9e1a7b3d5e6f708192a3b4c5d6e7f8091a2b"
FINGERPRINT = "sha256:" + "ab" * 32
CONTEXT = EventContext(subject=Subject(repo="acme/shop", commit=SHA))


def _result(case: str, status: S, message: str | None = None, **fields: Any) -> TestResult:
    failure = None
    if status in (S.FAILED, S.ERROR):
        kind = C.APPLICATION_BUG if status is S.FAILED else C.ENVIRONMENT_ERROR
        failure = Failure(classification=kind, message=message or f"{case} did not pass")
    return TestResult(
        test_case_id=case, name=case, status=status, steps_total=1, failure=failure, **fields
    )


def _report(
    status: S, *results: TestResult, mode: ExecutionMode = ExecutionMode.FULL, **fields: Any
) -> ExecutionReport:
    finished = status.is_terminal
    execution = TestExecution(
        id="20261201-102810-1a2b3c",
        project_id="shop",
        specification_id="checkout.retry",
        plan_id="checkout.retry.full.qa",
        mode=mode,
        category=TestCategory.FUNCTIONAL,
        environment="qa",
        status=status,
        created_at=T0,
        started_at=T0,
        finished_at=T0 + timedelta(seconds=110) if finished else None,
    )
    return ExecutionReport(execution=execution, results=results, **fields)


def _event(report: ExecutionReport, context: EventContext = CONTEXT) -> dict[str, Any]:
    event = build_event(report, context, event_id="evt-1", contract_version=contract_version())
    validate_event(event)  # every event in these tests matches the pinned contract
    return event


def test_passed_execution() -> None:
    report = _report(
        S.PASSED,
        _result("checkout.ok", S.PASSED),
        _result("checkout.again", S.PASSED),
        fingerprint=Fingerprint(value=FINGERPRINT, parts={}, test_cases={}),
    )

    event = _event(report)

    assert event == {
        "id": "evt-1",
        "type": "tests.completed",
        "occurred_at": "2026-12-01T10:30:00Z",
        "source": "di-quality",
        "contract_version": "0.48.0",
        "payload": {
            "execution_id": "20261201-102810-1a2b3c",
            "outcome": "passed",
            "counts": {"total": 2, "passed": 2, "failed": 0, "skipped": 0, "errored": 0},
            "subject": {"repo": "acme/shop", "commit": SHA, "environment": "qa"},
            "scope": "full",
            "started_at": "2026-12-01T10:28:10Z",
            "finished_at": "2026-12-01T10:30:00Z",
            "fingerprint": FINGERPRINT,
        },
    }


def test_failed_execution_with_everything() -> None:
    report = _report(
        S.FAILED,
        _result("checkout.ok", S.PASSED),
        _result("checkout.retry", S.FAILED, "Expected the failure screen;\n the spinner stayed."),
        _result("checkout.later", S.CANCELLED),
        mocked=("payment-gateway",),
    )
    context = EventContext(
        subject=Subject(repo="acme/shop", commit="4f2c9e1", version="1.4.0"),
        change="CHG-12",
        items=("TSK-57", "TSK-58", "TSK-57"),
        report_url="https://qa.example.com/executions/x/report.html",
    )

    payload = _event(report, context)["payload"]

    assert payload["outcome"] == "failed"
    assert payload["counts"] == {"total": 3, "passed": 1, "failed": 1, "skipped": 1, "errored": 0}
    assert payload["subject"] == {
        "repo": "acme/shop", "commit": "4f2c9e1", "environment": "qa", "version": "1.4.0"
    }  # fmt: skip
    assert payload["change"] == "CHG-12"
    assert payload["items"] == ["TSK-57", "TSK-58"]
    assert payload["failures"] == [
        {
            "test": "checkout.retry",
            "classification": "application_bug",
            "message": "Expected the failure screen; the spinner stayed.",
        }
    ]
    assert payload["mocked"] == ["payment-gateway"]
    assert payload["report_url"] == "https://qa.example.com/executions/x/report.html"


@pytest.mark.parametrize(
    ("status", "expected"),
    [(S.PASSED, "passed"), (S.FAILED, "failed"), (S.ERROR, "error"), (S.CANCELLED, "error")],
)
def test_outcome(status: S, expected: str) -> None:
    assert outcome(status) == expected


@pytest.mark.parametrize("status", [S.PENDING, S.RUNNING])
def test_unfinished_execution_has_no_event(status: S) -> None:
    with pytest.raises(EventError, match="has not finished"):
        build_event(_report(status), CONTEXT, event_id="e", contract_version="0.35.0")


def test_execution_that_could_not_start() -> None:
    adapter = Failure(classification=C.ENVIRONMENT_ERROR, message="playwright could not start")
    report = _report(S.ERROR, failure=adapter)

    payload = _event(report)["payload"]

    assert payload["outcome"] == "error"
    assert payload["counts"] == {"total": 0, "passed": 0, "failed": 0, "skipped": 0, "errored": 0}
    assert payload["failures"] == [
        {
            "test": "checkout.retry",
            "classification": "environment_error",
            "message": "playwright could not start",
        }
    ]


def test_failure_shown_by_every_test_case_is_listed_once() -> None:
    adapter = Failure(classification=C.ENVIRONMENT_ERROR, message="setup failed")
    report = _report(S.ERROR, _result("a", S.ERROR, "setup failed"), failure=adapter)

    assert [f["test"] for f in _event(report)["payload"]["failures"]] == ["a"]


def test_limits_of_the_contract() -> None:
    results = [_result(f"case-{n:02}", S.FAILED, "x" * 900) for n in range(25)]
    long_name = TestResult(
        test_case_id="c" * 120, name="n", status=S.ERROR, steps_total=1,
        failure=Failure(classification=C.TEST_DATA_ERROR, message="no user"),
    )  # fmt: skip
    report = _report(S.FAILED, long_name, *results, mocked=tuple(f"svc{n}" for n in range(60)))

    payload = _event(report)["payload"]

    failures = payload["failures"]
    assert len(failures) == 20
    assert failures[0] == {
        "test": "c" * 120,
        "classification": "test_data_error",
        "message": "no user",
    }
    assert len(failures[1]["message"]) == 500 and failures[1]["message"].endswith("…")
    assert len(payload["mocked"]) == 50
    assert payload["counts"]["failed"] == 25 and payload["counts"]["errored"] == 1


def test_redact_hook_masks_free_text() -> None:
    report = _report(S.FAILED, _result("a", S.FAILED, "token s3cr3t-value leaked"))
    event = build_event(
        report,
        CONTEXT,
        event_id="e",
        contract_version="0.35.0",
        redact=lambda text: text.replace("s3cr3t-value", "********"),
    )
    assert "s3cr3t-value" not in json.dumps(event)


@pytest.mark.parametrize(
    ("mode", "scope"),
    [
        (ExecutionMode.FE, "fe"),
        (ExecutionMode.BE, "be"),
        (ExecutionMode.FULL, "full"),
        (ExecutionMode.CONTRACT, "be"),
    ],
)
def test_scope_follows_the_mode(mode: ExecutionMode, scope: str) -> None:
    assert _event(_report(S.PASSED, mode=mode))["payload"]["scope"] == scope


def test_fingerprint_only_when_it_is_sha256() -> None:
    report = _report(S.PASSED, fingerprint=Fingerprint(value="md5:abc", parts={}, test_cases={}))
    assert "fingerprint" not in _event(report)["payload"]


def test_unfinished_timestamps_fall_back_to_now() -> None:
    report = _report(S.PASSED)
    report = report.model_copy(
        update={"execution": report.execution.model_copy(update={"finished_at": None})}
    )
    event = build_event(
        report,
        CONTEXT,
        event_id="e",
        contract_version="0.35.0",
        now=lambda: datetime(2026, 12, 1, 12, 0, 0, 999_000, tzinfo=UTC),
    )
    assert event["occurred_at"] == "2026-12-01T12:00:00Z"
    assert "finished_at" not in event["payload"]  # type: ignore[operator]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"repo": "shop", "commit": SHA}, "owner/name"),
        ({"repo": "acme/shop", "commit": "XYZ"}, "hex"),
        ({"repo": "acme/shop", "commit": SHA, "version": "v" * 101}, "version"),
    ],
)
def test_subject_is_checked(fields: dict[str, str], message: str) -> None:
    with pytest.raises(EventError, match=message):
        Subject(**fields)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"change": "chg-1"}, "change"),
        ({"items": ("TSK-1", "bad")}, "item"),
        ({"items": tuple(f"TSK-{n}" for n in range(101))}, "at most 100"),
        ({"report_url": "http://qa.example.com/r"}, "https"),
        ({"started_by": {"name": "Ola", "id": "s-1", "kind": "agent"}}, "person"),
        ({"started_by": {"name": "Ola", "kind": "human"}}, "id"),
        ({"started_by": {"name": "", "id": "s-1", "kind": "human"}}, "name"),
        ({"started_by": {"name": "Ola", "id": "s-1", "kind": "human", "owner": "x"}}, "person"),
    ],
)
def test_context_is_checked(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(EventError, match=message):
        EventContext(subject=CONTEXT.subject, **fields)


def test_started_by_is_the_signed_in_person() -> None:
    person = {"name": "Ola Nowak", "id": "6f1c2b9e-3a4d-4e5f-8a7b-9c0d1e2f3a4b", "kind": "human"}
    context = EventContext(subject=CONTEXT.subject, started_by=person)

    event = _event(_report(S.PASSED, _result("checkout.ok", S.PASSED)), context)

    assert event["payload"]["started_by"] == person
    assert "started_by" not in _event(_report(S.PASSED, _result("ok", S.PASSED)))["payload"]


# --- The pinned contract ------------------------------------------------------


def test_contract_example_validates() -> None:
    example = json.loads((contract_dir() / "examples/event-tests.completed.json").read_text())
    validate_event(example)


def test_contract_rejects_a_wrong_event() -> None:
    event = _event(_report(S.PASSED))
    event["payload"]["outcome"] = "green"
    with pytest.raises(ContractViolation, match=r"payload/outcome: 'green' is not one of"):
        validate_event(event)
    event["payload"]["outcome"] = "passed"
    del event["payload"]["subject"]
    with pytest.raises(ContractViolation, match="'subject' is a required property"):
        validate_event(event)


def test_pinned_contract_is_the_one_in_the_pin() -> None:
    pin = json.loads((ROOT / "tools/contract-pin.json").read_text())
    assert contract_dir() == ROOT / "contract"
    assert contract_version() == pin["version"] == "0.48.0"


def test_failures_known_flaky_to_di_quality_say_so() -> None:
    """Contract 0.47.0: only DI Quality's flaky test cases carry ``flaky: true``; a
    cancelled one is never marked, and without DI Quality's answer no failure has it."""
    report = _report(
        S.FAILED,
        _result("login.ok", S.FAILED),
        _result("login.slow", S.ERROR),
        _result("pay.card", S.FAILED),
        TestResult(
            test_case_id="pay.late",
            name="pay.late",
            status=S.CANCELLED,
            steps_total=1,
            failure=Failure(classification=C.ENVIRONMENT_ERROR, message="stopped"),
        ),
    )
    context = EventContext(
        subject=CONTEXT.subject, flaky=frozenset({"login.ok", "login.slow", "pay.late", "other"})
    )

    failures = _event(report, context)["payload"]["failures"]

    assert {f["test"]: f.get("flaky") for f in failures} == {
        "login.ok": True, "login.slow": True, "pay.card": None, "pay.late": None,
    }  # fmt: skip
    assert all("flaky" not in f for f in _event(report)["payload"]["failures"])
