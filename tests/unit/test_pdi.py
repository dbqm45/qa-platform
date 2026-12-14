"""Sending tests.completed to pdi: settings, signature, retries, subject (qa_execution.pdi)."""

import hashlib
import hmac
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from qa_execution import pdi
from qa_execution.pdi import (
    PdiSettings,
    PublishError,
    PublishOptions,
    event_report_url,
    option_problem,
    publish_report,
    repo_slug,
    resolve_subject,
    settings_from_env,
    sign,
)
from qa_schemas.enums import ExecutionMode, ExecutionStatus, FailureClassification, TestCategory
from qa_schemas.execution import TestExecution
from qa_schemas.project import Project, Repository
from qa_schemas.results import ExecutionReport, Failure, Fingerprint, TestResult

SECRET = "pdi-signing-secret-0123456789"
SETTINGS = PdiSettings("https://pdi.example.com/events/di-quality", SECRET)
SHA = "4f2c9e1a7b3d5e6f708192a3b4c5d6e7f8091a2b"
T0 = datetime(2026, 12, 1, 9, 28, 10, tzinfo=UTC)
NOW = T0.timestamp() + 120


def pdi_verify_signature(
    secret: str, timestamp: str | None, body: bytes, signature: str | None
) -> None:
    """pdi's ``verify_signature`` (pdi/src/pdi/inbox.py), re-implemented for the test."""
    assert timestamp and timestamp.isdigit()
    assert abs(NOW - int(timestamp)) <= 300
    assert signature and signature.startswith("v1=")
    expected = hmac.new(
        secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    assert hmac.compare_digest(signature[3:].encode(), expected.encode())


def _report(status: ExecutionStatus = ExecutionStatus.FAILED, **fields: Any) -> ExecutionReport:
    result = TestResult(
        test_case_id="checkout.retry",
        name="Retry",
        status=ExecutionStatus.FAILED,
        steps_total=1,
        failure=Failure(
            classification=FailureClassification.APPLICATION_BUG,
            message=f"login with token={SECRET} answered 500; Bearer abcdefgh1234",
        ),
    )
    execution = TestExecution(
        id="20261201-092810-1a2b3c", project_id="shop", specification_id="checkout.retry",
        plan_id="checkout.retry.be.qa", mode=ExecutionMode.BE, category=TestCategory.FUNCTIONAL,
        environment="qa", status=status, created_at=T0, started_at=T0,
        finished_at=T0 + timedelta(seconds=30),
    )  # fmt: skip
    return ExecutionReport(execution=execution, results=(result,), **fields)


class Receiver:
    """An httpx transport that answers with the given statuses, one per request."""

    def __init__(self, *answers: int | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, json={"error": f"echo {SECRET}"} if answer >= 400 else {})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def _send(receiver: Receiver, sleeps: list[float]) -> tuple[int, int]:
    event = {"type": "tests.completed", "id": "e"}
    return pdi.send_event(
        event, SETTINGS, transport=receiver.transport, sleep=sleeps.append, clock=lambda: NOW
    )


# --- Settings -------------------------------------------------------------------


def test_not_configured() -> None:
    assert settings_from_env({}) is None
    assert settings_from_env({"QA_PDI_EVENTS_URL": "  "}) is None


@pytest.mark.parametrize(
    ("base", "endpoint"),
    [
        ("https://pdi.example.com", "https://pdi.example.com/events/di-quality"),
        ("https://pdi.example.com/inbox/", "https://pdi.example.com/inbox/events/di-quality"),
        ("http://localhost:8787", "http://localhost:8787/events/di-quality"),
        ("http://127.0.0.1:8787/", "http://127.0.0.1:8787/events/di-quality"),
        ("http://[::1]:8787", "http://[::1]:8787/events/di-quality"),
    ],
)
def test_receiver_address(base: str, endpoint: str) -> None:
    env = {"QA_PDI_EVENTS_URL": base, "QA_PDI_SIGNING_SECRET": SECRET}
    settings = settings_from_env(env)
    assert settings is not None and settings.endpoint == endpoint
    assert SECRET not in repr(settings)


def _env(url: str, **extra: str) -> dict[str, str]:
    return {"QA_PDI_EVENTS_URL": url, "QA_PDI_SIGNING_SECRET": SECRET, **extra}


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"QA_PDI_EVENTS_URL": "https://pdi.example.com"}, "QA_PDI_SIGNING_SECRET is not"),
        ({"QA_PDI_SIGNING_SECRET": SECRET}, "QA_PDI_EVENTS_URL is not"),
        (_env("http://pdi.example.com"), "must use https://"),
        (_env("http://10.0.0.5:8787"), "must use https://"),
        (_env("ftp://pdi.example.com"), "must be an https:// URL"),
        (_env("https://u:p@pdi.example.com"), "credentials"),
        (_env("https://pdi.example.com?x=1"), "query"),
        (_env("https://pdi.example.com", QA_REPORT_BASE_URL="http://qa"), "QA_REPORT_BASE_URL"),
    ],
)
def test_bad_settings(env: dict[str, str], message: str) -> None:
    with pytest.raises(PublishError, match=message) as caught:
        settings_from_env(env)
    assert SECRET not in str(caught.value)


@pytest.mark.parametrize(
    ("options", "problem"),
    [
        (PublishOptions(), None),
        (PublishOptions(repo="acme/shop", commit=SHA.upper(), change="CHG-1"), None),
        (PublishOptions(repo="shop"), "--repo"),
        (PublishOptions(commit="main"), "--commit"),
        (PublishOptions(version=""), "--app-version"),
        (PublishOptions(change="CHG12"), "--change"),
        (PublishOptions(items=("TSK-1", "tsk-2")), "--item"),
    ],
)
def test_option_problem(options: PublishOptions, problem: str | None) -> None:
    found = option_problem(options)
    assert found is None if problem is None else (found or "").startswith(problem)


# --- Signature and sending -----------------------------------------------------------


def test_signature_is_the_one_pdi_verifies() -> None:
    body = b'{"type":"tests.completed"}'
    signature = sign(SECRET, "1764581290", body)
    expected = hmac.new(SECRET.encode(), b"1764581290." + body, hashlib.sha256).hexdigest()
    assert signature == f"v1={expected}"


def test_sent_once_with_pdi_headers() -> None:
    receiver, sleeps = Receiver(202), list[float]()
    assert _send(receiver, sleeps) == (202, 1)

    (request,) = receiver.requests
    assert request.method == "POST"
    assert str(request.url) == "https://pdi.example.com/events/di-quality"
    assert request.headers["content-type"] == "application/json"
    assert request.headers["x-pdi-event"] == "tests.completed"
    assert request.headers["x-pdi-timestamp"] == str(int(NOW))
    pdi_verify_signature(
        SECRET,
        request.headers["x-pdi-timestamp"],
        request.content,
        request.headers["x-pdi-signature"],
    )
    assert json.loads(request.content) == {"type": "tests.completed", "id": "e"}
    assert sleeps == []


def test_retries_on_503_with_backoff() -> None:
    receiver, sleeps = Receiver(503, httpx.ConnectError("refused"), 200), list[float]()
    assert _send(receiver, sleeps) == (200, 3)
    assert sleeps == [1.0, 2.0]
    assert len({r.content for r in receiver.requests}) == 1  # the same event, same id


def test_gives_up_after_three_attempts() -> None:
    receiver, sleeps = Receiver(503, 502, 500), list[float]()
    with pytest.raises(PublishError, match="after 3 attempts: HTTP 500") as caught:
        _send(receiver, sleeps)
    assert len(receiver.requests) == 3 and sleeps == [1.0, 2.0]
    assert SECRET not in str(caught.value) and "********" in str(caught.value)


def test_network_errors_are_retried() -> None:
    receiver, sleeps = Receiver(*(httpx.ConnectTimeout("slow") for _ in range(3))), list[float]()
    with pytest.raises(PublishError, match=r"network error \(ConnectTimeout\)"):
        _send(receiver, sleeps)
    assert len(receiver.requests) == 3


@pytest.mark.parametrize("status", [400, 401, 404, 409, 302])
def test_no_retry_on_a_refusal(status: int) -> None:
    receiver, sleeps = Receiver(status), list[float]()
    with pytest.raises(PublishError, match=f"pdi refused the event: HTTP {status}") as caught:
        _send(receiver, sleeps)
    assert len(receiver.requests) == 1 and sleeps == []
    assert SECRET not in str(caught.value)


def test_publish_report_masks_and_signs() -> None:
    receiver = Receiver(202)
    fingerprint = Fingerprint(
        value="sha256:" + "0" * 64, parts={}, test_cases={}, repositories={"api": SHA}
    )
    report = _report(fingerprint=fingerprint)
    project = Project(
        id="shop", name="Shop",
        repositories=(_repo("api", "https://github.com/acme/shop-api"),),
    )  # fmt: skip
    settings = PdiSettings(SETTINGS.endpoint, SECRET, "https://qa.example.com/runs/")

    publication = publish_report(
        report,
        project=project,
        root=Path("."),
        settings=settings,
        options=PublishOptions(change="CHG-12"),
        transport=receiver.transport,
    )

    (request,) = receiver.requests
    sent = json.loads(request.content)
    assert sent == publication.event
    assert SECRET not in request.content.decode()
    payload = sent["payload"]
    assert payload["subject"] == {"repo": "acme/shop-api", "commit": SHA, "environment": "qa"}
    assert payload["failures"][0]["message"] == (
        "login with token=******** answered 500; Bearer ********"
    )
    assert payload["report_url"] == "https://qa.example.com/runs/20261201-092810-1a2b3c/report.html"
    assert payload["change"] == "CHG-12" and payload["scope"] == "be"
    assert sent["contract_version"] == "0.38.0" and len(sent["id"]) == 36  # a UUID


def test_invalid_event_is_never_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    receiver = Receiver(202)
    monkeypatch.setattr(pdi, "contract_version", lambda: "not-a-version")
    with pytest.raises(pdi.ContractViolation, match="contract_version"):
        publish_report(
            _report(),
            project=Project(id="shop", name="Shop"),
            root=Path("."),
            settings=SETTINGS,
            options=PublishOptions(repo="acme/shop", commit=SHA),
            transport=receiver.transport,
        )
    assert receiver.requests == []


# --- Subject -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "slug"),
    [
        ("https://github.com/acme/shop", "acme/shop"),
        ("https://github.com/acme/shop.git", "acme/shop"),
        ("https://github.com/acme/shop/", "acme/shop"),
        ("git@github.com:acme/shop.git", "acme/shop"),
        ("ssh://git@github.com/acme/shop.git", "acme/shop"),
        ("https://gitlab.com/group/sub/shop", None),
        ("https://example.com/", None),
        ("/home/user/shop", None),
    ],
)
def test_repo_slug(url: str, slug: str | None) -> None:
    assert repo_slug(url) == slug


def _repo(name: str, url: str) -> Repository:
    return Repository.model_validate({"name": name, "url": url})


def _project(*repositories: Repository) -> Project:
    return Project(id="shop", name="Shop", repositories=repositories)


def _with_revisions(**revisions: str) -> ExecutionReport:
    fingerprint = Fingerprint(value="sha256:x", parts={}, test_cases={}, repositories=revisions)
    return _report(fingerprint=fingerprint)


def test_subject_from_options_alone() -> None:
    subject, notes = resolve_subject(
        _report(), _project(), Path("."), PublishOptions(repo="acme/shop", commit="ABCDEF1")
    )
    assert (subject.repo, subject.commit, notes) == ("acme/shop", "abcdef1", ())


def test_subject_from_the_only_repository() -> None:
    project = _project(_repo("api", "https://github.com/acme/api"))
    subject, notes = resolve_subject(
        _with_revisions(api=SHA + "+dirty"), project, Path("."), PublishOptions(version="2.0")
    )
    assert (subject.repo, subject.commit, subject.version) == ("acme/api", SHA, "2.0")
    assert notes == (f"repository api had uncommitted changes; reporting commit {SHA[:12]}",)


def test_subject_from_a_local_checkout(tmp_path: Path) -> None:
    checkout = tmp_path / "app"
    checkout.mkdir()
    git = ["git", "-C", str(checkout), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "remote", "add", "origin", "git@github.com:acme/app.git"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True)

    project = _project(Repository(name="app", path=Path("app")))
    subject, _ = resolve_subject(_report(), project, tmp_path, PublishOptions())  # no fingerprint

    assert (subject.repo, subject.commit) == ("acme/app", head.stdout.strip())


def test_repo_option_picks_one_of_several() -> None:
    project = _project(
        _repo("web", "https://github.com/acme/web"),
        _repo("api", "https://github.com/acme/api"),
    )
    report = _with_revisions(web="1" * 40, api="2" * 40)
    subject, _ = resolve_subject(report, project, Path("."), PublishOptions(repo="Acme/API"))
    assert (subject.repo, subject.commit) == ("Acme/API", "2" * 40)


@pytest.mark.parametrize(
    ("repositories", "revisions", "options", "message"),
    [
        ((), {}, PublishOptions(), "lists no repository"),
        ((), {}, PublishOptions(repo="acme/shop"), "pass --commit"),
        (
            (
                _repo("web", "https://github.com/a/web"),
                Repository(name="api", path=Path("missing")),
            ),
            {},
            PublishOptions(),
            "lists 2 repositories; pass --repo",
        ),
        (
            (Repository(name="api", path=Path("missing")),),
            {"api": SHA},
            PublishOptions(),
            "pass --repo owner/name",
        ),
        (
            (_repo("api", "https://github.com/acme/api"),),
            {"api": "unknown"},
            PublishOptions(),
            "no commit known of repository 'api'; pass --commit",
        ),
    ],
)
def test_subject_cannot_be_told(
    repositories: tuple[Repository, ...],
    revisions: dict[str, str],
    options: PublishOptions,
    message: str,
) -> None:
    with pytest.raises(PublishError, match=message):
        resolve_subject(_with_revisions(**revisions), _project(*repositories), Path("."), options)


def test_repo_option_with_the_only_repository_uses_its_commit() -> None:
    project = _project(_repo("api", "https://github.com/upstream/api"))
    subject, _ = resolve_subject(
        _with_revisions(api=SHA), project, Path("."), PublishOptions(repo="acme/api")
    )
    assert subject.commit == SHA


# --- Items -------------------------------------------------------------------------


def test_items_from_the_scenario_tags() -> None:
    report = _report(tags=("smoke", "PAY-124", "PAY-124:AC-2", "PAY-125:AC-1", "CHG-12"))

    items, note = pdi.event_items(report, PublishOptions(change="CHG-12"))

    assert items == ("PAY-124", "PAY-125")  # the change's own key is not an item
    assert note == "items from the scenario's tags: PAY-124, PAY-125"


def test_item_option_wins_over_tags() -> None:
    report = _report(tags=("PAY-124:AC-2",))
    assert pdi.event_items(report, PublishOptions(items=("TSK-57",))) == (("TSK-57",), None)
    assert pdi.event_items(_report(), PublishOptions()) == ((), None)


def test_at_most_the_contract_limit_of_items_from_tags() -> None:
    report = _report(tags=tuple(f"PAY-{n}" for n in range(1, 106)))

    items, note = pdi.event_items(report, PublishOptions())

    assert len(items) == 100 and items[-1] == "PAY-100"
    assert note is not None and note.startswith(
        "items from the scenario's tags (the first 100 of 105)"
    )


def test_publish_report_sends_items_from_tags() -> None:
    receiver = Receiver(202)
    report = _report(tags=("PAY-124:AC-2",))

    publication = publish_report(
        report,
        project=Project(id="shop", name="Shop"),
        root=Path("."),
        settings=SETTINGS,
        options=PublishOptions(repo="acme/shop", commit=SHA),
        transport=receiver.transport,
    )

    assert publication.event["payload"]["items"] == ["PAY-124"]
    assert publication.notes == ("items from the scenario's tags: PAY-124",)


def test_report_url_is_the_run_page_then_the_base_url() -> None:
    report = _report()
    run_id = report.execution.id
    page = f"https://quality.example.com/o/acme/p/shop/e/{run_id}"
    based = PdiSettings(SETTINGS.endpoint, SECRET, "https://qa.example.com/runs/")
    fallback = f"https://qa.example.com/runs/{run_id}/report.html"

    assert event_report_url(report, based, page) == (page, None)
    assert event_report_url(report, SETTINGS, None) == (None, None)
    assert event_report_url(report, based, None) == (fallback, None)
    url, note = event_report_url(report, SETTINGS, "http://localhost:3000/o/acme/p/shop/e/x")
    assert url is None
    assert note is not None and "http://localhost:3000/o/acme/p/shop/e/x is not sent" in note
    url, note = event_report_url(report, based, "https://quality.example.com/" + "x" * 2000)
    assert url == fallback and note is not None and "at most 2000" in note


def test_publish_report_sends_the_run_page() -> None:
    receiver = Receiver(202)
    page = "https://quality.example.com/o/acme/p/shop/e/one"
    publication = publish_report(
        _report(),
        project=Project(id="shop", name="Shop"),
        root=Path("."),
        settings=PdiSettings(SETTINGS.endpoint, SECRET, "https://qa.example.com/runs/"),
        options=PublishOptions(repo="acme/shop", commit=SHA),
        run_url=page,
        transport=receiver.transport,
    )
    assert publication.event["payload"]["report_url"] == page
    assert publication.notes == ()
