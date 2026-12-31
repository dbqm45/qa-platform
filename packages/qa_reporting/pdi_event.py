"""The suite contract event ``tests.completed`` built from one execution (pdi, DI Decision).

Pure: an :class:`ExecutionReport` plus what the report does not know (which
repository and commit were tested, the change and items) gives the event as a
JSON-ready dict. Checking it against the pinned contract and sending it is
``qa_execution.pdi``'s job.

Text from the application under test (failure messages) is data: it was
already redacted when the execution finished, is masked again here with the
always-on patterns, and is cut to the contract's limits.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from qa_schemas.enums import ExecutionMode, ExecutionStatus
from qa_schemas.results import ExecutionReport, Failure

EVENT_TYPE = "tests.completed"
EVENT_SOURCE = "di-quality"

MAX_FAILURES = 20
MAX_MESSAGE = 500
MAX_TEST_NAME = 300
MAX_CLASSIFICATION = 50
MAX_ITEMS = 100
MAX_MOCKED = 50
MAX_MOCKED_NAME = 200
MAX_VERSION = 100

KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9]+-[0-9]+$")
REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{7,40}$")
SHA256_FINGERPRINT = re.compile(r"^sha256:[0-9a-f]{64}$")

_OUTCOMES = {
    ExecutionStatus.PASSED: "passed",
    ExecutionStatus.FAILED: "failed",
    # The run could not be evaluated, or was interrupted: no trustworthy result.
    ExecutionStatus.ERROR: "error",
    ExecutionStatus.CANCELLED: "error",
}
_FLAKY_STATUSES = (ExecutionStatus.FAILED, ExecutionStatus.ERROR)
"""DI Quality judges flakiness of failed and errored test cases only."""
_SCOPES = {
    ExecutionMode.FE: "fe",
    ExecutionMode.BE: "be",
    ExecutionMode.FULL: "full",
    ExecutionMode.CONTRACT: "be",  # API contracts, no browser
}


class EventError(ValueError):
    """The event cannot be built from what is known (e.g. an unfinished execution)."""


@dataclass(frozen=True)
class Subject:
    """What was tested: the repository (``owner/name``) and commit of the application."""

    repo: str
    commit: str
    version: str | None = None

    def __post_init__(self) -> None:
        if not REPO_PATTERN.fullmatch(self.repo):
            raise EventError(f"repository must be owner/name, not {self.repo!r}")
        if not COMMIT_PATTERN.fullmatch(self.commit):
            raise EventError(f"commit must be 7-40 lowercase hex characters, not {self.commit!r}")
        if self.version is not None and not 0 < len(self.version) <= MAX_VERSION:
            raise EventError(f"version must be 1-{MAX_VERSION} characters")


@dataclass(frozen=True)
class EventContext:
    """What the event carries besides the report."""

    subject: Subject
    change: str | None = None
    items: Sequence[str] = field(default_factory=tuple)
    report_url: str | None = None
    started_by: Mapping[str, str] | None = None
    """The contract's ``actor`` who started the run (0.35.0): a signed-in person."""
    flaky: frozenset[str] = frozenset()
    """Test cases DI Quality already knew as flaky (0.47.0, ``failures[].flaky``)."""

    def __post_init__(self) -> None:
        if self.change is not None and not KEY_PATTERN.fullmatch(self.change):
            raise EventError(f"change must be a key like CHG-12, not {self.change!r}")
        for item in self.items:
            if not KEY_PATTERN.fullmatch(item):
                raise EventError(f"item must be a key like TSK-57, not {item!r}")
        if len(dict.fromkeys(self.items)) > MAX_ITEMS:
            raise EventError(f"at most {MAX_ITEMS} items")
        if self.report_url is not None and not self.report_url.startswith("https://"):
            raise EventError("the report URL must start with https://")
        if self.started_by is not None:
            actor = self.started_by
            if not set(actor) <= {"name", "id", "kind"} or actor.get("kind") != "human":
                raise EventError("started_by must be a person: name, id and kind human")
            if not all(isinstance(actor.get(k), str) and actor[k] for k in ("name", "id")):
                raise EventError("started_by needs a name and an id")


def outcome(status: ExecutionStatus) -> str:
    """``passed`` / ``failed`` / ``error`` of a finished execution."""
    try:
        return _OUTCOMES[status]
    except KeyError:
        raise EventError(f"the execution has not finished (it is {status.value})") from None


def build_event(
    report: ExecutionReport,
    context: EventContext,
    *,
    event_id: str,
    contract_version: str,
    redact: Callable[[str], str] = lambda text: text,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, object]:
    """The ``tests.completed`` envelope of one finished execution.

    ``redact`` masks free text once more before it leaves the machine.
    """
    execution = report.execution
    result = outcome(execution.status)
    statuses = [r.status for r in report.results]
    counts = {
        "total": len(statuses),
        "passed": statuses.count(ExecutionStatus.PASSED),
        "failed": statuses.count(ExecutionStatus.FAILED),
        "skipped": statuses.count(ExecutionStatus.CANCELLED),
        "errored": statuses.count(ExecutionStatus.ERROR),
    }
    subject: dict[str, object] = {
        "repo": context.subject.repo,
        "commit": context.subject.commit,
        "environment": execution.environment[:MAX_VERSION],
    }
    if context.subject.version is not None:
        subject["version"] = context.subject.version

    payload: dict[str, object] = {
        "execution_id": execution.id,
        "outcome": result,
        "counts": counts,
        "subject": subject,
    }
    if context.change is not None:
        payload["change"] = context.change
    if context.items:
        payload["items"] = list(dict.fromkeys(context.items))
    payload["scope"] = _SCOPES[execution.mode]
    if execution.started_at is not None:
        payload["started_at"] = _timestamp(execution.started_at)
    if execution.finished_at is not None:
        payload["finished_at"] = _timestamp(execution.finished_at)
    fingerprint = report.fingerprint.value if report.fingerprint else None
    if fingerprint is not None and SHA256_FINGERPRINT.fullmatch(fingerprint):
        payload["fingerprint"] = fingerprint
    failures = _failures(report, redact, context.flaky)
    if failures:
        payload["failures"] = failures
    mocked = [name[:MAX_MOCKED_NAME] for name in report.mocked if name][:MAX_MOCKED]
    if mocked:
        payload["mocked"] = mocked
    if context.report_url is not None:
        payload["report_url"] = context.report_url
    if context.started_by is not None:
        payload["started_by"] = {
            "name": redact(context.started_by["name"]),
            "id": context.started_by["id"],
            "kind": "human",
        }

    return {
        "id": event_id,
        "type": EVENT_TYPE,
        "occurred_at": _timestamp(execution.finished_at or now()),
        "source": EVENT_SOURCE,
        "contract_version": contract_version,
        "payload": payload,
    }


def _failures(
    report: ExecutionReport, redact: Callable[[str], str], flaky: frozenset[str] = frozenset()
) -> list[dict[str, object]]:
    """Test cases that did not pass, in order; the execution's own failure when no test
    case shows it (e.g. an adapter that could not start). A failed test case DI Quality
    already knew as flaky carries ``flaky: true``; the others carry no ``flaky`` at all,
    since only DI Quality can say a test is not flaky."""
    entries: list[dict[str, object]] = []
    for r in report.results:
        if r.failure is None or r.status is ExecutionStatus.PASSED:
            continue
        entry: dict[str, object] = dict(_failure(r.test_case_id, r.failure, redact))
        if r.test_case_id in flaky and r.status in _FLAKY_STATUSES:
            entry["flaky"] = True
        entries.append(entry)
    shown = {r.failure.message for r in report.results if r.failure is not None}
    if report.failure is not None and report.failure.message not in shown:
        entries.insert(0, dict(_failure(report.execution.specification_id, report.failure, redact)))
    return entries[:MAX_FAILURES]


def _failure(test: str, failure: Failure, redact: Callable[[str], str]) -> dict[str, str]:
    return {
        "test": _cut(test, MAX_TEST_NAME),
        "classification": failure.classification.value[:MAX_CLASSIFICATION],
        "message": _cut(redact(" ".join(failure.message.split())), MAX_MESSAGE),
    }


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
