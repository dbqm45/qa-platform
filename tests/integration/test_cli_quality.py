"""`qa test` / `qa rerun` / `qa execution upload` upload runs to DI Quality.

A local service on 127.0.0.1 checks every request as DI Quality does (path,
bearer token, body fields) and answers 201 for a new run, 200 for one sent again.
It takes the project's upload token, or the access token of the person signed in
with qa login (the fake identity service's ``ACCESS_TOKEN``).
"""

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from typer.testing import Result

from qa_cli.main import app
from tests.integration.test_cli_pdi import (  # noqa: F401
    SECRET,
    FakePdi,
    _execution_ids,
    _head,
    _qa,
    api_project,
    pdi_receiver,
    project,
    runner,
)
from tests.unit.test_suite_login import ACCESS_TOKEN, access_token, roles

TOKEN = "dqu_" + "q" * 43
PERSON_TOKEN = ACCESS_TOKEN
"""The access token the fake identity service gives."""


@dataclass
class FakeQuality:
    url: str
    answer: int | None = None
    """A fixed answer; by default 201 for a new run and 200 for one sent again."""
    runs: dict[str, dict[str, Any]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    public: str | None = None
    """The address the run pages are answered under, as PUBLIC_URL; by default the service's own."""
    senders: list[str] = field(default_factory=list)
    """Who sent each accepted run: ``token`` or ``person``."""
    organizations: list[str | None] = field(default_factory=list)
    """The X-Quality-Organization header of each request."""
    person_token: str = PERSON_TOKEN
    flaky_failures: bool = False
    """Answer every failed or errored test case of a run as already flaky (DI Quality 0.2.1)."""


@pytest.fixture
def quality_service() -> Iterator[FakeQuality]:
    fake = FakeQuality(url="")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["content-length"]))
            status = 401
            answer: dict[str, Any] = {"error": "the upload token is unknown, revoked or expired"}
            try:
                assert self.path == "/api/v1/executions", self.path
                assert self.headers["content-type"] == "application/json"
                fake.organizations.append(self.headers.get("x-quality-organization"))
                sender = {f"Bearer {TOKEN}": "token", f"Bearer {fake.person_token}": "person"}.get(
                    self.headers["authorization"]
                )
                if sender is not None:
                    run = json.loads(body)
                    assert set(run) <= {"results", "report_html", "junit_xml", "context"}
                    assert run["results"]["schema_version"] == 1
                    assert run["report_html"].lstrip().lower().startswith("<!doctype html")
                    run_id = run["results"]["execution"]["id"]
                    status = fake.answer or (200 if run_id in fake.runs else 201)
                    if status in (200, 201):
                        fake.runs[run_id] = run
                        fake.senders.append(sender)
                        answer = {"url": f"{fake.public or fake.url}/o/acme/p/shop/e/{run_id}"}
                        if fake.flaky_failures:
                            answer["flaky"] = [
                                r["test_case_id"]
                                for r in run["results"]["results"]
                                if r["status"] in ("failed", "error")
                            ]
                    elif status == 401 and sender == "person":
                        answer = {"error": "the sign-in is not valid (expired): run qa login again"}
                    else:
                        answer = {"error": "refused"}
            except Exception as error:
                fake.problems.append(repr(error))
                status, answer = 400, {"error": "bad request"}
            data = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            if status == 429:
                self.send_header("retry-after", "60")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    fake.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def shop(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: F811
    for name in ("QA_QUALITY_URL", "QA_QUALITY_TOKEN", "QA_QUALITY_ORG"):
        monkeypatch.delenv(name, raising=False)
    # Nobody signed in, whatever this machine's own session is.
    monkeypatch.setenv("QA_SUITE_SESSION_FILE", str(project / ".no-session.json"))
    return project


@pytest.fixture
def configured(
    shop: Path, quality_service: FakeQuality, monkeypatch: pytest.MonkeyPatch
) -> FakeQuality:
    monkeypatch.setenv("QA_QUALITY_URL", quality_service.url)
    monkeypatch.setenv("QA_QUALITY_TOKEN", TOKEN)
    return quality_service


def _no_token(result: Result) -> None:
    assert TOKEN not in result.output and TOKEN not in result.stderr


def test_every_execution_is_uploaded_after_qa_test(shop: Path, configured: FakeQuality) -> None:
    result = _qa("test", "-s", "orders.feature", "--change", "CHG-12", "--item", "TSK-57")

    assert result.exit_code == 1, result.output  # a test failed; uploading does not change it
    assert configured.problems == []
    ids = _execution_ids(result.output)
    assert sorted(configured.runs) == sorted(ids)
    run = configured.runs[ids[0]]
    assert run["context"] == {
        "repo": "acme/shop",
        "commit": _head(shop),
        "change": "CHG-12",
        "items": ["TSK-57"],
    }
    assert "<testsuite" in run["junit_xml"]
    assert "bob-password" not in json.dumps(configured.runs)  # masked like in the report
    assert result.output.count("quality: uploaded ") == 2
    assert f"{configured.url}/o/acme/p/shop/e/{ids[0]}" in result.output
    _no_token(result)


def test_nothing_is_uploaded_when_not_configured(shop: Path, quality_service: FakeQuality) -> None:
    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert quality_service.runs == {} and "quality" not in result.output


def test_no_upload(shop: Path, configured: FakeQuality) -> None:
    result = _qa("test", "-s", "health.feature", "--no-upload")

    assert result.exit_code == 0, result.output
    assert configured.runs == {} and "quality" not in result.output


def test_upload_without_configuration_is_reported(shop: Path) -> None:
    result = _qa("test", "-s", "health.feature", "--upload")

    assert result.exit_code == 0
    assert "quality: not uploaded: set QA_QUALITY_URL to upload runs (sign in with qa login" in (
        result.stderr
    )


def test_half_a_configuration_is_reported(shop: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QA_QUALITY_TOKEN", TOKEN)

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0
    assert "quality: not uploaded: QA_QUALITY_TOKEN is set but QA_QUALITY_URL is not" in (
        result.stderr
    )
    _no_token(result)


def test_a_refused_token_does_not_change_the_exit_code(
    shop: Path, quality_service: FakeQuality, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QA_QUALITY_URL", quality_service.url)
    monkeypatch.setenv("QA_QUALITY_TOKEN", "dqu_" + "x" * 43)

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert "not uploaded: DI Quality refused the token (HTTP 401: the upload token is" in (
        result.stderr
    )
    assert quality_service.runs == {}


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (413, "larger than DI Quality takes (HTTP 413"),
        (422, "DI Quality refused the run (HTTP 422: refused)"),
        (429, "DI Quality asks to wait (HTTP 429); upload it in 60 s"),
    ],
)
def test_other_refusals_are_reported(
    shop: Path, configured: FakeQuality, answer: int, message: str
) -> None:
    configured.answer = answer

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert message in result.stderr
    _no_token(result)


def test_an_unreachable_service_does_not_change_the_exit_code(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QA_QUALITY_URL", "http://127.0.0.1:9")  # nothing listens there
    monkeypatch.setenv("QA_QUALITY_TOKEN", TOKEN)
    monkeypatch.setattr("qa_execution.quality.BACKOFF_SECONDS", (0.0, 0.0))

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert "did not take the run after 3 attempts: network error" in result.stderr


def test_rerun_uploads_its_execution(shop: Path, configured: FakeQuality) -> None:
    first = _qa("test", "-s", "health.feature", "--no-upload")
    (first_id,) = _execution_ids(first.output)

    result = _qa("rerun", first_id)

    assert result.exit_code == 0, result.output
    (rerun_id,) = _execution_ids(result.output)
    assert list(configured.runs) == [rerun_id] and rerun_id != first_id


def test_execution_upload_sends_a_stored_run_again(shop: Path, configured: FakeQuality) -> None:
    first = _qa("test", "-s", "health.feature")
    (run_id,) = _execution_ids(first.output)
    assert "junit_xml" in configured.runs[run_id]

    result = _qa("execution", "upload", run_id[:15], "--change", "CHG-12")

    assert result.exit_code == 0, result.output
    assert f"uploaded again (replaced) {run_id} (HTTP 200)" in result.output
    assert "junit_xml" not in configured.runs[run_id]  # a stored run has no JUnit XML
    assert configured.runs[run_id]["context"]["change"] == "CHG-12"
    _no_token(result)


def test_execution_upload_fails_without_configuration(shop: Path) -> None:
    first = _qa("test", "-s", "health.feature")
    (run_id,) = _execution_ids(first.output)

    result = _qa("execution", "upload", run_id)

    assert result.exit_code == 1
    assert "Error: not uploaded: DI Quality is not configured" in result.stderr


def test_execution_upload_fails_on_a_refusal(shop: Path, configured: FakeQuality) -> None:
    first = _qa("test", "-s", "health.feature", "--no-upload")
    (run_id,) = _execution_ids(first.output)
    configured.answer = 422

    result = _qa("execution", "upload", run_id)

    assert result.exit_code == 1
    assert "Error: not uploaded: DI Quality refused the run (HTTP 422: refused)" in result.stderr


# --- With pdi: the run's page is the event's report_url ---------------------


@pytest.fixture
def both(
    configured: FakeQuality,
    pdi_receiver: FakePdi,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[FakeQuality, FakePdi]:
    monkeypatch.setenv("QA_PDI_EVENTS_URL", pdi_receiver.url)
    monkeypatch.setenv("QA_PDI_SIGNING_SECRET", SECRET)
    return configured, pdi_receiver


def _report_urls(pdi: FakePdi) -> dict[str, str | None]:
    return {e["payload"]["execution_id"]: e["payload"].get("report_url") for e in pdi.events}


def test_the_run_page_is_the_report_url(both: tuple[FakeQuality, FakePdi]) -> None:
    quality, pdi = both
    quality.public = "https://quality.example.test"
    result = _qa("test", "-s", "orders.feature")

    assert result.exit_code == 1, result.output
    assert quality.problems == [] and pdi.problems == []
    ids = _execution_ids(result.output)
    assert _report_urls(pdi) == {
        i: f"https://quality.example.test/o/acme/p/shop/e/{i}" for i in ids
    }
    for i in ids:  # uploaded first, so the event can name the page
        assert result.output.index(f"quality: uploaded {i}") < result.output.index(
            f"pdi: sent tests.completed for {i}"
        )
    _no_token(result)


def test_known_flaky_failures_are_marked_in_the_event(both: tuple[FakeQuality, FakePdi]) -> None:
    quality, pdi = both
    quality.public = "https://quality.example.test"
    quality.flaky_failures = True
    result = _qa("test", "-s", "orders.feature")

    assert result.exit_code == 1, result.output
    assert quality.problems == [] and pdi.problems == []
    failures = [f for e in pdi.events for f in e["payload"].get("failures", ())]
    marked = [f["test"] for f in failures if f.get("flaky") is True]
    assert marked, result.output
    assert "quality: known flaky (failed before too): " in result.output
    for test in marked:
        assert test in result.output


def test_without_di_quality_s_answer_no_failure_is_marked(
    both: tuple[FakeQuality, FakePdi],
) -> None:
    quality, pdi = both
    quality.public = "https://quality.example.test"
    _qa("test", "-s", "orders.feature")
    failures = [f for e in pdi.events for f in e["payload"].get("failures", ())]
    assert failures and all("flaky" not in f for f in failures)


def test_a_local_http_page_is_not_sent_but_noted(both: tuple[FakeQuality, FakePdi]) -> None:
    quality, pdi = both
    result = _qa("test", "-s", "orders.feature")

    assert result.exit_code == 1, result.output
    assert pdi.problems == [] and len(pdi.events) == 2
    assert set(_report_urls(pdi).values()) == {None}
    assert result.stderr.count(f"pdi: note: report_url: DI Quality's address {quality.url}/") == 2
    assert "only an https address" in result.stderr


def test_the_base_url_is_the_fallback(
    both: tuple[FakeQuality, FakePdi], monkeypatch: pytest.MonkeyPatch
) -> None:
    quality, pdi = both
    monkeypatch.setenv("QA_REPORT_BASE_URL", "https://reports.example.test/qa/")
    quality.answer = 401  # not uploaded: the run has no page
    result = _qa("test", "-s", "orders.feature")

    assert result.exit_code == 1, result.output
    assert result.stderr.count("quality: ") == 2 and "not uploaded" in result.stderr
    ids = _execution_ids(result.output)
    assert _report_urls(pdi) == {i: f"https://reports.example.test/qa/{i}/report.html" for i in ids}
    assert "report_url:" not in result.stderr


def test_without_an_upload_nor_a_base_url_the_event_has_no_report_url(
    both: tuple[FakeQuality, FakePdi],
) -> None:
    quality, pdi = both
    quality.answer = 401
    result = _qa("test", "-s", "orders.feature")

    assert result.exit_code == 1, result.output
    assert len(pdi.events) == 2 and set(_report_urls(pdi).values()) == {None}


# --- In the name of the person signed in with qa login (qa 0.2.5) -------------------


@pytest.fixture
def signed_in(
    shop: Path,
    quality_service: FakeQuality,
    suite_identity: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> FakeQuality:
    """QA_QUALITY_URL without QA_QUALITY_TOKEN, and a person signed in with qa login."""
    monkeypatch.setenv("QA_SUITE_SESSION_FILE", str(shop / ".config" / "session.json"))
    assert runner.invoke(app, ["login", "--issuer", suite_identity.issuer]).exit_code == 0
    monkeypatch.setenv("QA_QUALITY_URL", quality_service.url)
    return quality_service


def test_a_signed_in_person_uploads_without_a_token(
    signed_in: FakeQuality, suite_identity: Any
) -> None:
    result = _qa("test", "-s", "orders.feature")

    assert result.exit_code == 1, result.output
    assert signed_in.problems == []
    ids = _execution_ids(result.output)
    assert sorted(signed_in.runs) == sorted(ids)
    assert signed_in.senders == ["person", "person"]
    assert signed_in.organizations == [None, None]
    assert signed_in.runs[ids[0]]["context"]["started_by"] == {"name": "Ola Nowak"}
    assert result.output.count("quality: uploaded ") == 2
    # one refresh for started_by and the first upload, a fresh token for the second
    refreshes = [f for p, f in suite_identity.requests if f.get("grant_type") == "refresh_token"]
    assert len(refreshes) == 2 and all("scope" not in f for f in refreshes)
    assert PERSON_TOKEN not in result.output + result.stderr and "rt-1" not in result.stderr


def test_qa_quality_org_without_a_sign_in_to_that_organization_is_not_sent(
    signed_in: FakeQuality, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QA_QUALITY_ORG", "globex")

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert (
        "not uploaded: QA_QUALITY_ORG works only with a sign-in to that one organization: "
        "run qa login --organization globex"
    ) in result.stderr
    assert signed_in.senders == []


def test_a_sign_in_to_all_organizations_names_none(signed_in: FakeQuality) -> None:
    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert signed_in.senders == ["person"] and signed_in.organizations == [None]


def _sign_in_to(suite_identity: Any, organization: str, claim: Any) -> None:
    suite_identity.polls = ["ok"]
    suite_identity.access_token = access_token(claim)
    result = runner.invoke(app, ["login", "--organization", organization])
    assert result.exit_code == 0, result.output


def test_a_sign_in_to_one_organization_sends_without_naming_it(
    signed_in: FakeQuality, suite_identity: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sign_in_to(suite_identity, "globex", {"globex": roles("editor")})
    signed_in.person_token = suite_identity.access_token
    assert _qa("test", "-s", "health.feature").exit_code == 0
    monkeypatch.setenv("QA_QUALITY_ORG", "globex")
    assert _qa("test", "-s", "health.feature").exit_code == 0
    assert signed_in.senders == ["person", "person"]
    assert signed_in.organizations == [None, None], "the token names it"


def test_another_organization_than_the_sign_in_s_is_not_sent_to(
    signed_in: FakeQuality, suite_identity: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _qa("test", "-s", "health.feature", "--no-upload")
    (stored,) = _execution_ids(first.output)
    _sign_in_to(suite_identity, "acme", {"acme": roles("editor")})
    monkeypatch.setenv("QA_QUALITY_ORG", "globex")

    result = _qa("test", "-s", "health.feature")
    assert result.exit_code == 0, result.output
    why = (
        "you are signed in to the organization acme, but QA_QUALITY_ORG is globex; "
        "run qa login --organization globex, or unset QA_QUALITY_ORG"
    )
    assert f"not uploaded: {why}" in result.stderr
    again = _qa("execution", "upload", stored)
    assert again.exit_code == 1 and why in again.stderr
    assert signed_in.senders == []


def test_a_refreshed_token_for_more_organizations_is_not_sent(
    signed_in: FakeQuality, suite_identity: Any
) -> None:
    _sign_in_to(suite_identity, "acme", {"acme": roles("editor")})
    suite_identity.access_token = access_token({"acme": roles("editor"), "globex": roles("editor")})

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert "not uploaded: the identity service gives more than the organization acme" in (
        result.stderr
    )
    assert signed_in.senders == []


def test_a_bad_organization_is_reported(
    signed_in: FakeQuality, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QA_QUALITY_ORG", "Globex Inc")

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert "quality: not uploaded: QA_QUALITY_ORG is not an organization's alias" in result.stderr
    assert signed_in.runs == {}


def test_the_upload_token_wins_over_the_sign_in(
    signed_in: FakeQuality, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QA_QUALITY_TOKEN", TOKEN)
    monkeypatch.setenv("QA_QUALITY_ORG", "globex")

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert signed_in.senders == ["token"]
    assert signed_in.organizations == [None]  # the project is the token's
    _no_token(result)


def test_without_a_token_or_a_sign_in_the_run_is_not_uploaded(
    shop: Path, quality_service: FakeQuality, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QA_QUALITY_URL", quality_service.url)

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    (run_id,) = _execution_ids(result.output)
    assert (
        f"quality: {run_id} not uploaded: sign in with qa login, or set QA_QUALITY_TOKEN"
        in result.stderr
    )
    assert quality_service.runs == {}


def test_an_ended_sign_in_is_reported(signed_in: FakeQuality, suite_identity: Any) -> None:
    suite_identity.refresh_answer = "invalid_grant"

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    (run_id,) = _execution_ids(result.output)
    assert f"quality: {run_id} not uploaded: the sign-in has expired; run qa login again" in (
        result.stderr
    )
    assert signed_in.runs == {}


def test_a_sign_in_from_an_older_qa_must_be_renewed(signed_in: FakeQuality, shop: Path) -> None:
    path = shop / ".config" / "session.json"
    stored = json.loads(path.read_text())
    del stored["scope"]  # as qa 0.2.4 wrote it: openid only, no organizations
    path.write_text(json.dumps(stored))

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert "names no organizations; run qa login again" in result.stderr
    assert "note: started_by left out" not in result.stderr  # started_by still works
    assert signed_in.runs == {}


def test_a_refused_sign_in_is_reported(signed_in: FakeQuality) -> None:
    signed_in.answer = 401

    result = _qa("test", "-s", "health.feature")

    assert result.exit_code == 0, result.output
    assert "DI Quality refused your sign-in (HTTP 401: the sign-in is not valid" in result.stderr
    assert "create a new upload token" not in result.stderr


def test_execution_upload_in_the_person_s_name(signed_in: FakeQuality) -> None:
    first = _qa("test", "-s", "health.feature", "--no-upload")
    (run_id,) = _execution_ids(first.output)

    result = _qa("execution", "upload", run_id)

    assert result.exit_code == 0, result.output
    assert signed_in.senders == ["person"]
    assert "started_by" not in signed_in.runs[run_id].get("context", {})


def test_execution_upload_without_a_sign_in_fails(
    shop: Path, quality_service: FakeQuality, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _qa("test", "-s", "health.feature", "--no-upload")
    (run_id,) = _execution_ids(first.output)
    monkeypatch.setenv("QA_QUALITY_URL", quality_service.url)

    result = _qa("execution", "upload", run_id)

    assert result.exit_code == 1
    assert "Error: not uploaded: sign in with qa login, or set QA_QUALITY_TOKEN" in result.stderr
