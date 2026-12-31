"""Send the result of an execution to pdi (DI Decision) as the suite event ``tests.completed``.

Opt-in: nothing is sent unless ``QA_PDI_EVENTS_URL`` (the pdi receiver, https;
http only for localhost) and ``QA_PDI_SIGNING_SECRET`` are set. The event is
built by ``qa_reporting.pdi_event``, checked against the pinned suite contract
(``contract/event.schema.json``, ``tools/contract-pin.json``) and posted to
``<receiver>/events/di-quality`` with pdi's signature:

    x-pdi-signature: v1=<hex HMAC-SHA256(secret, "<x-pdi-timestamp>.<body>")>

A 2xx answer is done; a network error or a 5xx is retried with backoff; any
other answer stops. An event the contract rejects is a bug and is never sent.
The secret never appears in messages, output or logs.
"""

import hashlib
import hmac
import json
import re
import subprocess
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from jsonschema import Draft202012Validator

from qa_core.config import load_config
from qa_core.redaction import MASK, Redactor
from qa_execution.history import show_execution
from qa_reporting.pdi_event import (
    COMMIT_PATTERN,
    EVENT_TYPE,
    KEY_PATTERN,
    MAX_ITEMS,
    MAX_VERSION,
    REPO_PATTERN,
    EventContext,
    EventError,
    Subject,
    build_event,
)
from qa_reporting.traceability import item_keys
from qa_schemas.project import Project
from qa_schemas.results import ExecutionReport

EVENTS_URL_VARIABLE = "QA_PDI_EVENTS_URL"
SECRET_VARIABLE = "QA_PDI_SIGNING_SECRET"
REPORT_BASE_URL_VARIABLE = "QA_REPORT_BASE_URL"
SENDER_PATH = "/events/di-quality"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

ATTEMPTS = 3
BACKOFF_SECONDS = (1.0, 2.0)
"""Wait before the second and the third attempt."""
REQUEST_TIMEOUT_SECONDS = 10.0
GIT_TIMEOUT_SECONDS = 5
DETAIL_LIMIT = 200

_SLUG_URL = re.compile(r"^(?:https?|ssh|git)://(?:[^@/]+@)?[^/]+/([^/]+)/([^/]+?)(?:\.git)?/?$")
_SLUG_SCP = re.compile(r"^[^@\s/]+@[^:\s/]+:([^/]+)/([^/]+?)(?:\.git)?/?$")
_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
_DIRTY = "+dirty"


class PublishError(Exception):
    """The event could not be sent: configuration, subject or pdi's answer."""


class ContractViolation(Exception):
    """The event does not match the pinned contract: a bug in qa-platform, never sent."""


@dataclass(frozen=True)
class PdiSettings:
    endpoint: str
    """``<receiver>/events/di-quality``."""
    secret: str = field(repr=False)
    report_base_url: str | None = None
    """https base under which ``<execution id>/report.html`` is published, if any."""


@dataclass(frozen=True)
class PublishOptions:
    """What the report does not know; given on the command line."""

    repo: str | None = None
    commit: str | None = None
    version: str | None = None
    change: str | None = None
    items: Sequence[str] = ()


def option_problem(options: PublishOptions) -> str | None:
    """What is wrong with the options (to refuse them before tests run), or None."""
    if options.repo is not None and not REPO_PATTERN.fullmatch(options.repo):
        return f"--repo must be owner/name, not {options.repo!r}"
    if options.commit is not None and not COMMIT_PATTERN.fullmatch(options.commit.lower()):
        return f"--commit must be 7-40 hex characters, not {options.commit!r}"
    if options.version is not None and not 0 < len(options.version) <= MAX_VERSION:
        return f"--app-version must be 1-{MAX_VERSION} characters"
    if options.change is not None and not KEY_PATTERN.fullmatch(options.change):
        return f"--change must be a key like CHG-12, not {options.change!r}"
    for item in options.items:
        if not KEY_PATTERN.fullmatch(item):
            return f"--item must be a key like TSK-57, not {item!r}"
    if len(set(options.items)) > MAX_ITEMS:
        return f"at most {MAX_ITEMS} --item values"
    return None


def event_items(
    report: ExecutionReport, options: PublishOptions
) -> tuple[tuple[str, ...], str | None]:
    """The event's ``items`` and a note on where they came from.

    ``--item`` wins; without it, the story keys of the scenario's ``@KEY`` and
    ``@KEY:AC-n`` tags (the ``--change`` key left out), at most ``MAX_ITEMS``.
    """
    if options.items:
        return tuple(options.items), None
    keys = [key for key in item_keys(report.tags) if key != options.change]
    if not keys:
        return (), None
    shown = keys[:MAX_ITEMS]
    more = f" (the first {MAX_ITEMS} of {len(keys)})" if len(keys) > MAX_ITEMS else ""
    return tuple(shown), f"items from the scenario's tags{more}: {', '.join(shown)}"


@dataclass(frozen=True)
class Publication:
    execution_id: str
    event: dict[str, Any]
    status: int
    attempts: int
    notes: tuple[str, ...] = ()


def settings_from_env(env: Mapping[str, str]) -> PdiSettings | None:
    """None when pdi is not configured (neither variable set); PublishError when half is."""
    url = env.get(EVENTS_URL_VARIABLE, "").strip()
    secret = env.get(SECRET_VARIABLE, "")
    if not url and not secret:
        return None
    if not url:
        raise PublishError(f"{SECRET_VARIABLE} is set but {EVENTS_URL_VARIABLE} is not")
    if not secret:
        raise PublishError(f"{EVENTS_URL_VARIABLE} is set but {SECRET_VARIABLE} is not")
    report_base = env.get(REPORT_BASE_URL_VARIABLE, "").strip() or None
    if report_base is not None and not _is_https_url(report_base):
        raise PublishError(f"{REPORT_BASE_URL_VARIABLE} must be an https:// URL")
    return PdiSettings(events_endpoint(url), secret, report_base)


def events_endpoint(base: str) -> str:
    """The receiver's address for DI Quality; https, or http on this machine only."""
    parts = urlsplit(base)
    host = parts.hostname
    if parts.scheme not in ("https", "http") or not host:
        raise PublishError(f"{EVENTS_URL_VARIABLE} must be an https:// URL")
    if parts.scheme == "http" and host not in LOCAL_HOSTS:
        raise PublishError(
            f"{EVENTS_URL_VARIABLE} must use https:// (http only for localhost, 127.0.0.1 or ::1)"
        )
    if parts.username or parts.password or parts.query or parts.fragment:
        raise PublishError(
            f"{EVENTS_URL_VARIABLE} must not contain credentials, a query or a fragment"
        )
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}{SENDER_PATH}"


def _is_https_url(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme == "https" and bool(parts.hostname) and not parts.username


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """``v1=<hex HMAC-SHA256(secret, "<timestamp>.<body>")>``, as pdi verifies it."""
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return f"v1={digest.hexdigest()}"


# --- Contract ---------------------------------------------------------------


def contract_dir() -> Path:
    """The pinned copy of the suite contract (``tools/sync_contract.py``)."""
    here = Path(__file__).resolve().parent
    for candidate in (here / "contract", here.parents[1] / "contract"):
        if (candidate / "contract.json").is_file():
            return candidate
    raise ContractViolation("the pinned suite contract (contract/) is missing")


@cache
def _contract() -> tuple[str, Draft202012Validator]:
    root = contract_dir()
    version = json.loads((root / "contract.json").read_text(encoding="utf-8"))["version"]
    schema = json.loads((root / "event.schema.json").read_text(encoding="utf-8"))
    return str(version), Draft202012Validator(schema)


def contract_version() -> str:
    return _contract()[0]


def validate_event(event: Mapping[str, Any]) -> None:
    """Raise ContractViolation when ``event`` does not match ``event.schema.json``."""
    errors = sorted(_contract()[1].iter_errors(event), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        where = "/".join(str(p) for p in first.absolute_path) or "(event)"
        raise ContractViolation(
            f"the {EVENT_TYPE} event does not match contract {contract_version()}: "
            f"{where}: {first.message}"
        )


# --- Subject ----------------------------------------------------------------


def repo_slug(url: str) -> str | None:
    """``owner/name`` of a GitHub-style remote (https, ssh or ``git@host:owner/name``)."""
    match = _SLUG_URL.match(url.strip()) or _SLUG_SCP.match(url.strip())
    return f"{match[1]}/{match[2]}" if match else None


@dataclass(frozen=True)
class _Candidate:
    name: str
    slug: str | None
    commit: str | None
    dirty: bool


def resolve_subject(
    report: ExecutionReport, project: Project, root: Path, options: PublishOptions
) -> tuple[Subject, tuple[str, ...]]:
    """The tested repository and commit: the options, else the project's repository.

    The commit is the one the fingerprint recorded when the execution ran (``git
    rev-parse HEAD`` of the repository's local ``path`` now, for older results);
    the name comes from the repository's ``url`` or its ``origin`` remote.
    """
    if options.repo is not None and options.commit is not None:
        return _subject(options.repo, options.commit.lower(), options.version), ()
    recorded = report.fingerprint.repositories if report.fingerprint else None
    candidates = [
        _candidate(repo.name, repo.url, repo.path, root, recorded) for repo in project.repositories
    ]

    chosen: _Candidate | None = None
    if options.repo is not None:
        matches = [c for c in candidates if c.slug and c.slug.lower() == options.repo.lower()]
        if len(matches) == 1:
            chosen = matches[0]
        elif not matches and len(candidates) == 1:
            chosen = candidates[0]  # the only repository, named on the command line
    elif len(candidates) == 1:
        chosen = candidates[0]
    elif not candidates:
        raise PublishError("qa.yaml lists no repository; pass --repo owner/name and --commit SHA")
    else:
        raise PublishError(
            f"qa.yaml lists {len(candidates)} repositories; pass --repo owner/name "
            "to say which one was tested"
        )

    repo = options.repo or (chosen.slug if chosen else None)
    if repo is None:
        name = chosen.name if chosen else "?"
        raise PublishError(
            f"cannot tell the owner/name of repository {name!r} (no GitHub-style url "
            "or origin remote); pass --repo owner/name"
        )
    commit = options.commit.lower() if options.commit else (chosen.commit if chosen else None)
    if commit is None:
        where = f" of repository {chosen.name!r}" if chosen else ""
        raise PublishError(f"no commit known{where}; pass --commit SHA")

    notes: list[str] = []
    if options.commit is None and chosen is not None and chosen.dirty:
        notes.append(
            f"repository {chosen.name} had uncommitted changes; reporting commit {commit[:12]}"
        )
    return _subject(repo, commit, options.version), tuple(notes)


def _subject(repo: str, commit: str, version: str | None) -> Subject:
    try:
        return Subject(repo=repo, commit=commit, version=version)
    except EventError as error:
        raise PublishError(str(error)) from None


def _candidate(
    name: str,
    url: object | None,
    path: Path | None,
    root: Path,
    recorded: Mapping[str, str] | None,
) -> _Candidate:
    checkout = (root / path).resolve() if path is not None else None
    slug = repo_slug(str(url)) if url is not None else None
    if slug is None and checkout is not None:
        remote = _git(checkout, "remote", "get-url", "origin")
        slug = repo_slug(remote) if remote else None
    revision = recorded.get(name) if recorded is not None else None
    if revision is None and recorded is None and checkout is not None:
        revision = _git(checkout, "rev-parse", "HEAD")
    dirty = bool(revision and revision.endswith(_DIRTY))
    head = revision.removesuffix(_DIRTY) if revision else None
    commit = head if head and _FULL_SHA.fullmatch(head) else None
    return _Candidate(name, slug, commit, dirty)


def _git(path: Path, *args: str) -> str | None:
    if not path.is_dir():
        return None
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(path), *args],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


# --- Sending ----------------------------------------------------------------


def send_event(
    event: Mapping[str, Any],
    settings: PdiSettings,
    *,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
) -> tuple[int, int]:
    """POST the signed event; ``(status, attempts)`` on a 2xx, else PublishError."""
    body = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode()
    wait = sleep or time.sleep
    now = clock or time.time
    problem = ""
    with httpx.Client(
        timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False, transport=transport
    ) as client:
        for attempt in range(1, ATTEMPTS + 1):
            timestamp = str(int(now()))
            headers = {
                "content-type": "application/json",
                "x-pdi-event": str(event["type"]),
                "x-pdi-timestamp": timestamp,
                "x-pdi-signature": sign(settings.secret, timestamp, body),
            }
            try:
                response = client.post(settings.endpoint, content=body, headers=headers)
            except httpx.TransportError as error:
                problem = f"network error ({type(error).__name__})"
            else:
                if 200 <= response.status_code < 300:
                    return response.status_code, attempt
                detail = _detail(response, settings.secret)
                if response.status_code < 500:
                    raise PublishError(
                        f"pdi refused the event: HTTP {response.status_code}{detail}"
                    )
                problem = f"HTTP {response.status_code}{detail}"
            if attempt < ATTEMPTS:
                wait(BACKOFF_SECONDS[attempt - 1])
    raise PublishError(f"pdi did not accept the event after {ATTEMPTS} attempts: {problem}")


def _detail(response: httpx.Response, secret: str) -> str:
    text = " ".join(response.text.split())[:DETAIL_LIMIT].replace(secret, MASK)
    return f" ({text})" if text else ""


REPORT_URL_LIMIT = 2000
"""The contract's ``tests_completed.report_url`` maxLength."""


def event_report_url(
    report: ExecutionReport, settings: PdiSettings, run_url: str | None
) -> tuple[str | None, str | None]:
    """The event's ``report_url`` and a note when DI Quality's address could not be used.

    The run's page in DI Quality comes first. ``QA_REPORT_BASE_URL`` is the fallback for a run that
    was not uploaded (or whose address cannot go in the event): the contract takes only https.
    """
    note = None
    if run_url is not None:
        if run_url.startswith("https://") and len(run_url) <= REPORT_URL_LIMIT:
            return run_url, None
        note = (
            f"report_url: DI Quality's address {run_url[:200]} is not sent "
            "(the event takes only an https address of at most 2000 characters)"
        )
    if settings.report_base_url:
        base = f"{settings.report_base_url.rstrip('/')}/{report.execution.id}/report.html"
        return base, note
    return None, note


# --- Use cases --------------------------------------------------------------


def publish_report(
    report: ExecutionReport,
    *,
    project: Project,
    root: Path,
    settings: PdiSettings,
    options: PublishOptions,
    started_by: Mapping[str, str] | None = None,
    run_url: str | None = None,
    flaky: Sequence[str] = (),
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Publication:
    """Build, check and send the event of one finished execution.

    ``started_by`` is the signed-in person (``qa_execution.suite_login.current_actor``), if any.
    ``run_url`` is the run's page in DI Quality, as its upload answered; see ``event_report_url``.
    ``flaky``: the test cases DI Quality's upload answer named as already flaky; they get
    ``failures[].flaky`` (contract 0.47.0). Without DI Quality nothing is marked.
    """
    subject, notes = resolve_subject(report, project, root, options)
    items, item_note = event_items(report, options)
    if item_note is not None:
        notes = (*notes, item_note)
    report_url, url_note = event_report_url(report, settings, run_url)
    if url_note is not None:
        notes = (*notes, url_note)
    try:
        context = EventContext(
            subject=subject,
            change=options.change,
            items=items,
            report_url=report_url,
            started_by=started_by,
            flaky=frozenset(flaky),
        )
        event = build_event(
            report,
            context,
            event_id=str(uuid.uuid4()),
            contract_version=contract_version(),
            redact=Redactor([settings.secret]).redact,
        )
    except EventError as error:
        raise PublishError(str(error)) from None
    validate_event(event)
    status, attempts = send_event(event, settings, transport=transport, sleep=sleep)
    return Publication(report.execution.id, event, status, attempts, notes)


def publish_execution(
    config_path: Path,
    execution_id: str,
    *,
    settings: PdiSettings,
    options: PublishOptions,
    started_by: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Publication:
    """Send the event of a stored execution again (``qa execution publish``)."""
    details = show_execution(config_path, execution_id)
    if details.report is None:
        raise PublishError(
            f"execution {details.execution.id} has no results.json (it may have been "
            "interrupted); nothing to send"
        )
    return publish_report(
        details.report,
        project=load_config(config_path).project,
        root=config_path.resolve().parent,
        settings=settings,
        options=options,
        started_by=started_by,
        transport=transport,
        sleep=sleep,
    )
