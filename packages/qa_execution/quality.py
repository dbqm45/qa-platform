"""Upload a finished execution to DI Quality, the suite's service for test results and reports.

Opt-in: nothing is sent unless ``QA_QUALITY_URL`` (the service, https; http only
for localhost) is set. Then one of two credentials:

- ``QA_QUALITY_TOKEN``, an upload token of the project (``dqu_…``, created on the
  project's page in DI Quality): for CI. The project is the token's; DI Quality
  refuses a run of another project (422).
- without it, the person signed in with ``qa login``: the session's fresh access
  token, so the run is sent in their name (since 0.2.5). DI Quality finds the
  project by qa.yaml's ``project.id`` in an organization where the person is an
  editor or admin. A sign-in works in one organization (DI Quality 0.2.0): a
  person who is an editor or admin in several signs in to one with
  ``qa login --organization``. ``QA_QUALITY_ORG`` only checks that sign-in; no
  header names the organization any more.

One request per execution:

    POST <QA_QUALITY_URL>/api/v1/executions
    authorization: Bearer <token>
    { "results": <results.json>, "report_html": <report.html>,
      "junit_xml": <JUnit XML>?, "context": { repo, commit, change, items, started_by }? }

``201`` is a new run, ``200`` a run sent again (it replaces the stored one); both
answer ``{"url": ...}``, the run's page, and since DI Quality 0.2.1 ``"flaky"``: the
test cases that failed in this run and were already flaky before it (the same steps
passed and failed on one commit in one environment; DV8). They become
``failures[].flaky`` of the ``tests.completed`` event. A network error or a 5xx is retried with
backoff, a 429 after its ``Retry-After`` when that is short; any other answer
stops. No token ever appears in messages, output or logs.
"""

import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from qa_core.config import load_config
from qa_core.redaction import MASK
from qa_execution.history import show_execution
from qa_execution.pdi import LOCAL_HOSTS, PublishError, PublishOptions, resolve_subject
from qa_execution.suite_login import ORGANIZATION_PATTERN
from qa_schemas.base import STABLE_ID_PATTERN
from qa_schemas.project import Project
from qa_schemas.results import ExecutionReport

URL_VARIABLE = "QA_QUALITY_URL"
TOKEN_VARIABLE = "QA_QUALITY_TOKEN"
ORGANIZATION_VARIABLE = "QA_QUALITY_ORG"
API_PATH = "/api/v1/executions"
TOKEN_PATTERN = re.compile(r"^dqu_[A-Za-z0-9_-]{43}$")
SIGN_IN_HINT = f"sign in with qa login, or set {TOKEN_VARIABLE}"

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
"""DI Quality's limit for one request body; a larger run is refused before sending."""
ATTEMPTS = 3
BACKOFF_SECONDS = (1.0, 2.0)
"""Wait before the second and the third attempt."""
MAX_RETRY_AFTER_SECONDS = 10
"""A 429 asking to wait longer is not waited for: the upload stops with the wait named."""
REQUEST_TIMEOUT_SECONDS = 60.0
DETAIL_LIMIT = 200
MAX_FLAKY = 1000
"""More flaky test cases than this in one answer is not a run's; the list is then ignored."""
_STABLE_ID = re.compile(STABLE_ID_PATTERN)


class UploadError(Exception):
    """The run was not uploaded: configuration, files or DI Quality's answer."""


@dataclass(frozen=True)
class QualitySettings:
    endpoint: str
    """``<QA_QUALITY_URL>/api/v1/executions``."""
    token: str | None = field(repr=False)
    """The upload token; None: the person signed in with qa login (``as_person()``)."""
    organization: str | None = None
    """``QA_QUALITY_ORG``: the organization the person must be signed in to with qa login."""
    person: bool = False
    """The token is a person's access token from qa login, not an upload token."""


def as_person(
    settings: QualitySettings, access_token: str, signed_in_to: str | None = None
) -> QualitySettings:
    """The settings that send runs in the name of the person signed in with qa login.

    ``signed_in_to``: the one organization the access token is for (``qa login --organization``).
    UploadError when ``QA_QUALITY_ORG`` names another, or names one for a sign-in to all the
    person's organizations: DI Quality no longer takes the organization from the request.
    """
    named = settings.organization
    if named is not None and signed_in_to is None:
        raise UploadError(
            f"{ORGANIZATION_VARIABLE} works only with a sign-in to that one organization: "
            f"run qa login --organization {named}"
        )
    if named is not None and named != signed_in_to:
        raise UploadError(
            f"you are signed in to the organization {signed_in_to}, but {ORGANIZATION_VARIABLE} "
            f"is {named}; run qa login --organization {named}, or unset {ORGANIZATION_VARIABLE}"
        )
    return QualitySettings(settings.endpoint, access_token, person=True)


@dataclass(frozen=True)
class Upload:
    execution_id: str
    status: int
    """201: a new run; 200: the run was sent before and is replaced."""
    url: str | None
    attempts: int
    notes: tuple[str, ...] = ()
    flaky: tuple[str, ...] = ()
    """Test cases of the run DI Quality already knew as flaky; empty when it said nothing."""


@dataclass(frozen=True)
class Answer:
    """DI Quality's answer to a taken run."""

    status: int
    url: str | None
    attempts: int
    flaky: tuple[str, ...] = ()


def settings_from_env(env: Mapping[str, str]) -> QualitySettings | None:
    """None when DI Quality is not configured; UploadError when the settings are wrong.

    Without ``QA_QUALITY_TOKEN`` the settings have no token: the run goes in the name of
    the person signed in with qa login, whose access token ``as_person()`` adds.
    """
    url = env.get(URL_VARIABLE, "").strip()
    token = env.get(TOKEN_VARIABLE, "").strip()
    organization = env.get(ORGANIZATION_VARIABLE, "").strip() or None
    if not url and not token:
        return None
    if not url:
        raise UploadError(f"{TOKEN_VARIABLE} is set but {URL_VARIABLE} is not")
    if token and not TOKEN_PATTERN.fullmatch(token):
        raise UploadError(
            f"{TOKEN_VARIABLE} is not a DI Quality upload token (dqu_…, from the project's page)"
        )
    if organization is not None and not ORGANIZATION_PATTERN.fullmatch(organization):
        raise UploadError(
            f"{ORGANIZATION_VARIABLE} is not an organization's alias (lower-case letters, digits "
            "and -)"
        )
    return QualitySettings(executions_endpoint(url), token or None, organization)


def executions_endpoint(base: str) -> str:
    """DI Quality's upload address; https, or http on this machine only."""
    parts = urlsplit(base)
    host = parts.hostname
    if parts.scheme not in ("https", "http") or not host:
        raise UploadError(f"{URL_VARIABLE} must be an https:// URL")
    if parts.scheme == "http" and host not in LOCAL_HOSTS:
        raise UploadError(
            f"{URL_VARIABLE} must use https:// (http only for localhost, 127.0.0.1 or ::1)"
        )
    if parts.username or parts.password or parts.query or parts.fragment:
        raise UploadError(f"{URL_VARIABLE} must not contain credentials, a query or a fragment")
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}{API_PATH}"


# --- The request ------------------------------------------------------------


def upload_context(
    report: ExecutionReport,
    *,
    project: Project,
    root: Path,
    options: PublishOptions,
    started_by: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """What results.json does not know, and notes on what was left out.

    The repository and commit as for pdi (``--repo``/``--commit``, else qa.yaml's
    repository and the fingerprint); when they cannot be told, they are left out
    with a note, never guessed. ``items`` are only the ``--item`` keys: DI Quality
    reads the scenario's ``@KEY`` tags from results.json itself. Of the signed-in
    person only the name is sent.
    """
    context: dict[str, Any] = {}
    notes: tuple[str, ...] = ()
    try:
        subject, notes = resolve_subject(report, project, root, options)
    except PublishError as error:
        notes = (f"repository and commit left out: {error}",)
    else:
        context["repo"] = subject.repo
        context["commit"] = subject.commit
    if options.change is not None:
        context["change"] = options.change
    if options.items:
        context["items"] = list(dict.fromkeys(options.items))
    if started_by and started_by.get("name"):
        context["started_by"] = {"name": started_by["name"]}
    return context, notes


def upload_body(
    results_path: Path | None,
    report_path: Path | None,
    junit_xml: str | None,
    context: Mapping[str, Any],
) -> bytes:
    """The request body: the execution's own files as they are on disk."""
    if results_path is None or not results_path.is_file():
        raise UploadError("results.json is missing (the execution may have been interrupted)")
    if report_path is None or not report_path.is_file():
        raise UploadError("report.html is missing; nothing to upload")
    try:
        results = json.loads(results_path.read_text(encoding="utf-8"))
        report_html = report_path.read_text(encoding="utf-8")
    except (OSError, ValueError) as error:
        raise UploadError(f"cannot read the execution's files: {error}") from None
    body: dict[str, Any] = {"results": results, "report_html": report_html}
    if junit_xml is not None:
        body["junit_xml"] = junit_xml
    if context:
        body["context"] = dict(context)
    data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadError(
            f"the run is {len(data) / 1024 / 1024:.1f} MB, more than DI Quality's "
            f"{MAX_UPLOAD_BYTES // 1024 // 1024} MB"
        )
    return data


def send_upload(
    body: bytes,
    settings: QualitySettings,
    *,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Answer:
    """POST the run; its answer on a 200 or 201, else UploadError."""
    wait = sleep or time.sleep
    token = settings.token
    if token is None:
        raise UploadError(f"no credential for DI Quality: {SIGN_IN_HINT}")
    headers = {
        "authorization": f"Bearer {token}",
        "content-type": "application/json",
    }
    problem = ""
    with httpx.Client(
        timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False, transport=transport
    ) as client:
        for attempt in range(1, ATTEMPTS + 1):
            delay = BACKOFF_SECONDS[attempt - 1] if attempt < ATTEMPTS else 0.0
            try:
                response = client.post(settings.endpoint, content=body, headers=headers)
            except httpx.TransportError as error:
                problem = f"network error ({type(error).__name__})"
            else:
                status = response.status_code
                if status in (200, 201):
                    return Answer(status, _url(response), attempt, _flaky(response))
                detail = _detail(response, token)
                if status == 429:
                    retry_after = _retry_after(response)
                    if retry_after is None or retry_after > MAX_RETRY_AFTER_SECONDS:
                        later = f" in {retry_after} s" if retry_after is not None else " later"
                        raise UploadError(
                            f"DI Quality asks to wait (HTTP 429); upload it{later} with "
                            "qa execution upload <id>"
                        )
                    problem, delay = f"HTTP 429{detail}", float(retry_after)
                elif status >= 500:
                    problem = f"HTTP {status}{detail}"
                else:
                    raise UploadError(_refusal(status, detail, person=settings.person))
            if attempt < ATTEMPTS:
                wait(delay)
    raise UploadError(f"DI Quality did not take the run after {ATTEMPTS} attempts: {problem}")


def _refusal(status: int, detail: str, *, person: bool = False) -> str:
    if status == 401 and person:
        return f"DI Quality refused your sign-in (HTTP 401{detail})"
    if status == 401:
        return (
            f"DI Quality refused the token (HTTP 401{detail}); create a new upload token "
            "on the project's page"
        )
    if status in (403, 404, 409) and person:
        return f"DI Quality refused the run (HTTP {status}{detail})"
    if status == 413:
        return f"the run is larger than DI Quality takes (HTTP 413{detail})"
    if status == 422:
        return f"DI Quality refused the run (HTTP 422{detail})"
    return f"DI Quality refused the upload: HTTP {status}{detail}"


def _url(response: httpx.Response) -> str | None:
    try:
        url = response.json().get("url")
    except (ValueError, AttributeError):
        return None
    return url if isinstance(url, str) and url.startswith(("https://", "http://")) else None


def _flaky(response: httpx.Response) -> tuple[str, ...]:
    """The answer's ``flaky`` test case ids; nothing when the list is missing or not one."""
    try:
        flaky = response.json().get("flaky")
    except (ValueError, AttributeError):
        return ()
    if not isinstance(flaky, list) or len(flaky) > MAX_FLAKY:
        return ()
    if not all(isinstance(case, str) and _STABLE_ID.fullmatch(case) for case in flaky):
        return ()
    return tuple(dict.fromkeys(flaky))


def _retry_after(response: httpx.Response) -> int | None:
    value = response.headers.get("retry-after", "").strip()
    return int(value) if value.isdigit() else None


def _detail(response: httpx.Response, token: str) -> str:
    text = response.text
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        error = None
    if isinstance(error, str):
        text = error
    text = " ".join(text.split())[:DETAIL_LIMIT].replace(token, MASK)
    return f": {text}" if text else ""


# --- Use cases --------------------------------------------------------------


def upload_report(
    report: ExecutionReport,
    *,
    results_path: Path | None,
    report_path: Path | None,
    junit_xml: str | None,
    project: Project,
    root: Path,
    settings: QualitySettings,
    options: PublishOptions,
    started_by: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Upload:
    """Upload one finished execution with its report (and JUnit XML, when given)."""
    context, notes = upload_context(
        report, project=project, root=root, options=options, started_by=started_by
    )
    body = upload_body(results_path, report_path, junit_xml, context)
    answer = send_upload(body, settings, transport=transport, sleep=sleep)
    return Upload(
        report.execution.id, answer.status, answer.url, answer.attempts, notes, answer.flaky
    )


def upload_execution(
    config_path: Path,
    execution_id: str,
    *,
    settings: QualitySettings,
    options: PublishOptions,
    started_by: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Upload:
    """Upload a stored execution (again, ``qa execution upload``); without JUnit XML."""
    details = show_execution(config_path, execution_id)
    if details.report is None:
        raise UploadError(
            f"execution {details.execution.id} has no results.json (it may have been "
            "interrupted); nothing to upload"
        )
    return upload_report(
        details.report,
        results_path=details.results_path,
        report_path=details.report_path,
        junit_xml=None,
        project=load_config(config_path).project,
        root=config_path.resolve().parent,
        settings=settings,
        options=options,
        started_by=started_by,
        transport=transport,
        sleep=sleep,
    )
