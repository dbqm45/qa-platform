"""Uploading runs to DI Quality: settings, answers, retries, context (qa_execution.quality)."""

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from qa_execution import quality
from qa_execution.pdi import PublishOptions
from qa_execution.quality import (
    QualitySettings,
    UploadError,
    settings_from_env,
    upload_body,
    upload_context,
    upload_report,
)
from qa_schemas.project import Project
from tests.unit.test_pdi import SHA, _repo, _report, _with_revisions

TOKEN = "dqu_" + "A" * 43
SETTINGS = QualitySettings("https://quality.example.com/api/v1/executions", TOKEN)
RUN_URL = "https://quality.example.com/o/acme/p/shop/e/20261201-092810-1a2b3c"


class Service:
    """An httpx transport answering like DI Quality, one answer per request."""

    def __init__(self, *answers: int | Exception | httpx.Response) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        if answer in (200, 201):
            return httpx.Response(answer, json={"url": RUN_URL})
        return httpx.Response(answer, json={"error": f"refused, token {TOKEN}"})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def _send(service: Service, sleeps: list[float]) -> tuple[int, str | None, int]:
    answer = quality.send_upload(b"{}", SETTINGS, transport=service.transport, sleep=sleeps.append)
    return answer.status, answer.url, answer.attempts


# --- Settings -------------------------------------------------------------------


def test_not_configured() -> None:
    assert settings_from_env({}) is None
    assert settings_from_env({"QA_QUALITY_URL": " ", "QA_QUALITY_TOKEN": ""}) is None


@pytest.mark.parametrize(
    ("base", "endpoint"),
    [
        ("https://quality.example.com", "https://quality.example.com/api/v1/executions"),
        ("https://quality.example.com/", "https://quality.example.com/api/v1/executions"),
        ("http://localhost:3000", "http://localhost:3000/api/v1/executions"),
        ("http://127.0.0.1:3000/", "http://127.0.0.1:3000/api/v1/executions"),
    ],
)
def test_service_address(base: str, endpoint: str) -> None:
    settings = settings_from_env({"QA_QUALITY_URL": base, "QA_QUALITY_TOKEN": TOKEN})
    assert settings is not None and settings.endpoint == endpoint
    assert TOKEN not in repr(settings)


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"QA_QUALITY_TOKEN": TOKEN}, "QA_QUALITY_TOKEN is set but QA_QUALITY_URL is not"),
        (
            {"QA_QUALITY_URL": "https://q.example.com", "QA_QUALITY_ORG": "Acme Inc"},
            "QA_QUALITY_ORG is not an organization's alias",
        ),
        ({"QA_QUALITY_URL": "http://q.example.com", "QA_QUALITY_TOKEN": TOKEN}, "https://"),
        ({"QA_QUALITY_URL": "ftp://q.example.com", "QA_QUALITY_TOKEN": TOKEN}, "https://"),
        (
            {"QA_QUALITY_URL": "https://u:p@q.example.com", "QA_QUALITY_TOKEN": TOKEN},
            "credentials",
        ),
        (
            {"QA_QUALITY_URL": "https://q.example.com", "QA_QUALITY_TOKEN": "shps_secret-value"},
            "not a DI Quality upload token",
        ),
    ],
)
def test_bad_settings(env: dict[str, str], message: str) -> None:
    with pytest.raises(UploadError, match=message) as caught:
        settings_from_env(env)
    assert "secret-value" not in str(caught.value) and TOKEN not in str(caught.value)


def test_without_a_token_the_person_signed_in_sends() -> None:
    settings = settings_from_env({"QA_QUALITY_URL": "https://q.example.com"})
    assert settings == QualitySettings("https://q.example.com/api/v1/executions", None)
    person = quality.as_person(settings, "person-access")
    assert person.person and person.token == "person-access" and person.organization is None
    assert "person-access" not in repr(person)


def test_the_organization_is_never_sent_in_a_header() -> None:
    env = {"QA_QUALITY_URL": "https://q.example.com", "QA_QUALITY_ORG": "globex"}
    settings = settings_from_env(env)
    assert settings is not None and settings.organization == "globex"
    with pytest.raises(UploadError, match="run qa login --organization globex"):
        quality.as_person(settings, "person-access")

    service = Service(201)
    quality.send_upload(
        b"{}", quality.as_person(settings, "person-access", "globex"), transport=service.transport
    )
    (request,) = service.requests
    assert request.headers["authorization"] == "Bearer person-access"
    assert "x-quality-organization" not in request.headers


def test_an_upload_token_sends_no_organization() -> None:
    settings = QualitySettings(SETTINGS.endpoint, TOKEN, "globex")
    service = Service(201)
    quality.send_upload(b"{}", settings, transport=service.transport)
    assert "x-quality-organization" not in service.requests[0].headers


def test_no_credential_is_not_sent() -> None:
    with pytest.raises(UploadError, match="sign in with qa login, or set QA_QUALITY_TOKEN"):
        quality.send_upload(b"{}", QualitySettings(SETTINGS.endpoint, None))


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (401, "DI Quality refused your sign-in (HTTP 401: refused"),
        (403, "DI Quality refused the run (HTTP 403: refused"),
        (404, "DI Quality refused the run (HTTP 404: refused"),
        (409, "DI Quality refused the run (HTTP 409: refused"),
    ],
)
def test_a_person_s_refusals(status: int, message: str) -> None:
    person = quality.as_person(SETTINGS, "person-access")
    with pytest.raises(UploadError, match=re.escape(message)) as e:
        quality.send_upload(b"{}", person, transport=Service(status).transport)
    assert "upload token" not in str(e.value)


# --- Answers --------------------------------------------------------------------


def test_new_run_is_201_with_its_page() -> None:
    service, sleeps = Service(201), list[float]()
    assert _send(service, sleeps) == (201, RUN_URL, 1)
    (request,) = service.requests
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert request.headers["content-type"] == "application/json"
    assert sleeps == []


def test_a_run_sent_again_is_200() -> None:
    assert _send(Service(200), list[float]())[0] == 200


def test_an_answer_without_a_url_still_counts() -> None:
    service = Service(httpx.Response(201, json={"url": "javascript:alert(1)"}))
    assert _send(service, list[float]()) == (201, None, 1)


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (401, "refused the token (HTTP 401: refused, token ********); create a new upload token"),
        (413, "larger than DI Quality takes (HTTP 413"),
        (422, "DI Quality refused the run (HTTP 422: refused"),
        (400, "DI Quality refused the upload: HTTP 400"),
    ],
)
def test_a_refusal_stops_at_once(status: int, message: str) -> None:
    service, sleeps = Service(status), list[float]()
    with pytest.raises(UploadError, match=re.escape(message)) as e:
        _send(service, sleeps)
    assert len(service.requests) == 1 and sleeps == []
    assert TOKEN not in str(e.value)


def test_a_short_429_is_waited_for() -> None:
    busy = httpx.Response(429, headers={"retry-after": "3"}, json={"error": "too many uploads"})
    service, sleeps = Service(busy, 201), list[float]()
    assert _send(service, sleeps) == (201, RUN_URL, 2)
    assert sleeps == [3.0]


def test_a_long_429_is_not_waited_for() -> None:
    busy = httpx.Response(429, headers={"retry-after": "120"}, json={"error": "too many"})
    service, sleeps = Service(busy), list[float]()
    with pytest.raises(
        UploadError, match=re.escape("wait (HTTP 429); upload it in 120 s with qa execution")
    ):
        _send(service, sleeps)
    assert sleeps == []


def test_5xx_and_network_errors_are_retried_with_backoff() -> None:
    service, sleeps = Service(503, httpx.ConnectError("refused"), 201), list[float]()
    assert _send(service, sleeps) == (201, RUN_URL, 3)
    assert sleeps == [1.0, 2.0]


def test_gives_up_after_three_attempts() -> None:
    service, sleeps = (
        Service(httpx.ConnectError("x"), 502, httpx.ReadTimeout("slow")),
        list[float](),
    )
    with pytest.raises(
        UploadError, match=re.escape("after 3 attempts: network error (ReadTimeout)")
    ):
        _send(service, sleeps)
    assert sleeps == [1.0, 2.0]


# --- Body and context -------------------------------------------------------------


def _files(tmp_path: Path) -> tuple[Path, Path]:
    report = _report()
    results = tmp_path / "results.json"
    results.write_text(report.model_dump_json(), encoding="utf-8")
    html = tmp_path / "report.html"
    html.write_text("<!DOCTYPE html><title>Report</title>", encoding="utf-8")
    return results, html


def test_body_holds_the_files_as_they_are(tmp_path: Path) -> None:
    results, html = _files(tmp_path)
    body = json.loads(upload_body(results, html, "<testsuites/>", {"change": "CHG-12"}))
    assert body["results"] == json.loads(results.read_text())
    assert body["report_html"].startswith("<!DOCTYPE html>")
    assert body["junit_xml"] == "<testsuites/>"
    assert body["context"] == {"change": "CHG-12"}


def test_body_without_junit_or_context(tmp_path: Path) -> None:
    results, html = _files(tmp_path)
    assert set(json.loads(upload_body(results, html, None, {}))) == {"results", "report_html"}


def test_missing_files_are_not_uploaded(tmp_path: Path) -> None:
    results, html = _files(tmp_path)
    with pytest.raises(UploadError, match=r"results\.json is missing"):
        upload_body(None, html, None, {})
    with pytest.raises(UploadError, match=r"report\.html is missing"):
        upload_body(results, tmp_path / "gone.html", None, {})


def test_a_run_over_the_limit_is_refused_before_sending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results, html = _files(tmp_path)
    monkeypatch.setattr(quality, "MAX_UPLOAD_BYTES", 100)
    with pytest.raises(UploadError, match="more than DI Quality's"):
        upload_body(results, html, None, {})


def _shop() -> Project:
    return Project(
        id="shop",
        name="Shop",
        repositories=(_repo("shop", "https://github.com/acme/shop"),),
    )


def test_context_from_the_project_and_options() -> None:
    report = _with_revisions(shop=SHA)
    options = PublishOptions(change="CHG-12", items=("TSK-57", "TSK-57", "TSK-58"))
    started_by = {"name": "Ola Nowak", "id": "a-suite-id", "kind": "human"}

    context, notes = upload_context(
        report, project=_shop(), root=Path("."), options=options, started_by=started_by
    )

    assert context == {
        "repo": "acme/shop",
        "commit": SHA,
        "change": "CHG-12",
        "items": ["TSK-57", "TSK-58"],
        "started_by": {"name": "Ola Nowak"},  # never the suite id
    }
    assert notes == ()


def test_repository_and_commit_left_out_with_a_note() -> None:
    project = Project(id="shop", name="Shop")
    context, notes = upload_context(
        _report(), project=project, root=Path("."), options=PublishOptions()
    )
    assert context == {}
    assert notes == (
        "repository and commit left out: qa.yaml lists no repository; "
        "pass --repo owner/name and --commit SHA",
    )


def test_upload_report_sends_one_request(tmp_path: Path) -> None:
    results, html = _files(tmp_path)
    service = Service(201)
    options = PublishOptions(repo="acme/shop", commit=SHA)

    upload = upload_report(
        _report(),
        results_path=results,
        report_path=html,
        junit_xml=None,
        project=_shop(),
        root=tmp_path,
        settings=SETTINGS,
        options=options,
        transport=service.transport,
        sleep=lambda _: None,
    )

    assert (upload.execution_id, upload.status, upload.url) == (
        "20261201-092810-1a2b3c",
        201,
        RUN_URL,
    )
    sent: dict[str, Any] = json.loads(service.requests[0].content)
    assert sent["context"] == {"repo": "acme/shop", "commit": SHA}
    assert sent["results"]["execution"]["id"] == "20261201-092810-1a2b3c"


@pytest.mark.parametrize(
    ("flaky", "expected"),
    [
        (["login.ok", "pay.card", "login.ok"], ("login.ok", "pay.card")),
        ([], ()),
        (None, ()),
        ("login.ok", ()),  # not a list
        (["login.ok", "Not An Id"], ()),  # one bad id: the whole list is not trusted
        (["login.ok", 7], ()),
        ([f"case-{i}" for i in range(quality.MAX_FLAKY + 1)], ()),
    ],
)
def test_the_answer_names_the_known_flaky_test_cases(
    flaky: object, expected: tuple[str, ...]
) -> None:
    body: dict[str, object] = {"url": RUN_URL}
    if flaky is not None:
        body["flaky"] = flaky
    answer = quality.send_upload(
        b"{}", SETTINGS, transport=Service(httpx.Response(201, json=body)).transport
    )
    assert (answer.url, answer.flaky) == (RUN_URL, expected)


def test_upload_report_carries_the_known_flaky_test_cases(tmp_path: Path) -> None:
    results, html = _files(tmp_path)
    service = Service(httpx.Response(200, json={"url": RUN_URL, "flaky": ["login.ok"]}))
    upload = upload_report(
        _report(),
        results_path=results,
        report_path=html,
        junit_xml=None,
        project=_shop(),
        root=tmp_path,
        settings=SETTINGS,
        options=PublishOptions(repo="acme/shop", commit=SHA),
        transport=service.transport,
        sleep=lambda _: None,
    )
    assert (upload.status, upload.flaky) == (200, ("login.ok",))
