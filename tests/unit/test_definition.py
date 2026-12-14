"""Reading a story from DI Definition or a saved answer (qa_execution.definition, step D2)."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from qa_execution import definition
from qa_execution.definition import (
    DefinitionSettings,
    StorySourceError,
    check_key,
    fetch_story,
    read_story_file,
    settings_from_env,
    story_from_answer,
)
from qa_schemas.story import AcceptanceCriterion, Story

TOKEN = "read-token-for-test-0123456789"
SETTINGS = DefinitionSettings("https://definition.example.com", TOKEN)

SOURCE: dict[str, Any] = {
    "key": "PAY-125",
    "type": "story",
    "title": "Retry payment",
    "url": "https://demo.atlassian.net/browse/PAY-125",
    "acceptanceCriteria": [
        "Given a failed payment, when the user taps Retry, then the payment is sent again.",
        "While retrying, the Retry button is disabled.",
    ],
    "acScenarios": [
        {
            "id": "AC-1",
            "format": "gwt",
            "given": ["a failed payment"],
            "when": "the user taps Retry",
            "then": ["the payment is sent again"],
            "text": "Given a failed payment, when the user taps Retry, then the payment is sent "
            "again.",
            "mainAction": "taps retry",
            "extraActions": [],
        },
        {"id": "AC-2", "format": "free", "text": "While retrying, the Retry button is disabled"},
    ],
}
ANSWER: dict[str, Any] = {
    "item": {
        "key": "PAY-125",
        "title": "Retry payment",
        "readiness": "not_ready",
        "blockingIssues": ["Idempotency strategy missing"],
        "health": 41,
    },
    "source": SOURCE,
    "children": [],
    "decisions": [],
}


class Server:
    """A fake DI Definition: one answer, and what it was asked."""

    def __init__(self, status: int = 200, body: Any = ANSWER, *, raw: bytes | None = None) -> None:
        self.status = status
        self.body = raw if raw is not None else json.dumps(body).encode()
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, content=self.body)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def problem(detail: str) -> dict[str, Any]:
    return {"type": "about:blank", "title": "Not Found", "status": 404, "detail": detail}


# --- settings ---------------------------------------------------------------


def test_settings_from_env() -> None:
    settings = settings_from_env(
        {
            "QA_DEFINITION_URL": "https://definition.example.com/",
            "QA_DEFINITION_TOKEN": f" {TOKEN} ",
            "QA_DEFINITION_WORKSPACE": "team-a",
        }
    )

    assert settings == DefinitionSettings("https://definition.example.com", TOKEN, "team-a")
    assert settings.item_url("PAY-1") == "https://definition.example.com/api/w/team-a/items/PAY-1"
    assert SETTINGS.item_url("PAY-1") == "https://definition.example.com/api/items/PAY-1"


def test_local_http_and_no_token() -> None:
    settings = settings_from_env({"QA_DEFINITION_URL": "http://127.0.0.1:4399"})

    assert settings == DefinitionSettings("http://127.0.0.1:4399")


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({}, "set QA_DEFINITION_URL"),
        ({"QA_DEFINITION_URL": "http://definition.example.com"}, "must be an https:// URL"),
        ({"QA_DEFINITION_URL": "ftp://definition.example.com"}, "must be an https:// URL"),
        ({"QA_DEFINITION_URL": "https://"}, "must be an https:// URL"),
        ({"QA_DEFINITION_URL": "https://u:p@definition.example.com"}, "plain address"),
        ({"QA_DEFINITION_URL": "https://definition.example.com?x=1"}, "plain address"),
        ({"QA_DEFINITION_URL": "https://definition.example.com/api"}, "without /api"),
        (
            {"QA_DEFINITION_URL": "https://d.example.com", "QA_DEFINITION_WORKSPACE": "Team A"},
            "workspace id",
        ),
    ],
)
def test_bad_settings(env: dict[str, str], message: str) -> None:
    with pytest.raises(StorySourceError, match=message):
        settings_from_env(env)


@pytest.mark.parametrize("key", ["pay-1", "PAY", "PAY-", "P-1", "PAY-1/../x", ""])
def test_bad_keys(key: str) -> None:
    with pytest.raises(StorySourceError, match="looks like PAY-124"):
        check_key(key)


# --- reading from the server ------------------------------------------------


def test_fetch_story() -> None:
    server = Server()

    story = fetch_story("PAY-125", SETTINGS, transport=server.transport)

    (request,) = server.requests
    assert str(request.url) == "https://definition.example.com/api/items/PAY-125"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert story.key == "PAY-125"
    assert story.title == "Retry payment"
    assert story.type == "story"
    assert story.readiness == "not_ready"
    assert story.blocking == ("Idempotency strategy missing",)
    assert [c.id for c in story.criteria] == ["AC-1", "AC-2"]
    first = story.criteria[0]
    assert (first.format, first.given, first.when, first.then) == (
        "gwt",
        ("a failed payment",),
        "the user taps Retry",
        ("the payment is sent again",),
    )
    assert story.unnumbered == ()


def test_no_token_no_header() -> None:
    server = Server()

    fetch_story("PAY-125", DefinitionSettings("https://d.example.com"), transport=server.transport)

    assert "authorization" not in server.requests[0].headers


def test_workspace_address() -> None:
    server = Server()

    fetch_story(
        "PAY-125",
        DefinitionSettings("https://d.example.com", None, "team-a"),
        transport=server.transport,
    )

    assert str(server.requests[0].url) == "https://d.example.com/api/w/team-a/items/PAY-125"


@pytest.mark.parametrize(
    ("server", "token", "message"),
    [
        (Server(401, {"detail": "token"}), None, "QA_DEFINITION_TOKEN is not set \\(HTTP 401\\)"),
        (Server(401, {}), TOKEN, "QA_DEFINITION_TOKEN is not accepted \\(HTTP 401\\)"),
        (Server(403, {}), TOKEN, "refused the token for PAY-125 \\(HTTP 403\\)"),
        (Server(404, problem("No work item PAY-125")), TOKEN, "HTTP 404: No work item PAY-125"),
        (Server(404, problem("No workspace nope")), TOKEN, "HTTP 404: No workspace nope"),
        (Server(404, raw=b"<html>"), TOKEN, "HTTP 404: no work item PAY-125"),
        (Server(500, {"title": "Internal Server Error"}), TOKEN, "HTTP 500: Internal Server"),
        (Server(502, raw=b""), TOKEN, "HTTP 502$"),
        (Server(raw=b"<html>"), TOKEN, "not JSON"),
        (Server(body=[1, 2]), TOKEN, "not a JSON object"),
        (Server(body={**ANSWER, "source": None}), TOKEN, "has no source"),
        (Server(body={**ANSWER, "source": {**SOURCE, "key": "PAY-9"}}), TOKEN, "PAY-9 instead"),
    ],
)
def test_server_problems(server: Server, token: str | None, message: str) -> None:
    settings = DefinitionSettings("https://d.example.com", token)

    with pytest.raises(StorySourceError, match=message):
        fetch_story("PAY-125", settings, transport=server.transport)


def test_the_token_never_shows_in_a_message() -> None:
    server = Server(500, {"detail": f"bad token {TOKEN} for you"})

    with pytest.raises(StorySourceError) as caught:
        fetch_story("PAY-125", SETTINGS, transport=server.transport)

    assert TOKEN not in str(caught.value)
    assert "bad token ******** for you" in str(caught.value)


def test_a_long_detail_is_cut() -> None:
    server = Server(500, {"detail": "x" * 1000})

    with pytest.raises(StorySourceError) as caught:
        fetch_story("PAY-125", SETTINGS, transport=server.transport)

    assert len(str(caught.value)) < 260


def test_an_oversized_answer_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(definition, "MAX_ANSWER_BYTES", 100)

    with pytest.raises(StorySourceError, match="larger than"):
        fetch_story("PAY-125", SETTINGS, transport=Server().transport)


def test_redirects_are_not_followed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://elsewhere.example.com/"})

    with pytest.raises(StorySourceError, match="HTTP 302"):
        fetch_story("PAY-125", SETTINGS, transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (httpx.ConnectTimeout("slow"), "did not answer in time"),
        (httpx.ConnectError("refused"), "cannot reach DI Definition .*ConnectError"),
    ],
)
def test_network_problems(error: httpx.HTTPError, message: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(StorySourceError, match=message):
        fetch_story("PAY-125", SETTINGS, transport=httpx.MockTransport(handler))


# --- answer shapes ----------------------------------------------------------


def test_criteria_without_ids_are_kept_apart() -> None:
    source = {key: value for key, value in SOURCE.items() if key != "acScenarios"}

    story = story_from_answer({"item": ANSWER["item"], "source": source}, origin="answer")

    assert story.criteria == ()
    assert story.unnumbered == tuple(SOURCE["acceptanceCriteria"])


def test_a_bare_source_has_no_readiness() -> None:
    story = story_from_answer(SOURCE, origin="file")

    assert story.readiness is None
    assert story.blocking == ()
    assert len(story.criteria) == 2


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({**ANSWER, "item": "x"}, "item must be an object"),
        ({**SOURCE, "acScenarios": "AC-1"}, "unexpected shape"),
        ({**SOURCE, "acScenarios": [{"format": "free", "text": "x"}]}, "unexpected shape"),
        ({**SOURCE, "acScenarios": [{"id": "AC-0", "format": "free", "text": "x"}]}, "id"),
        ({**SOURCE, "acScenarios": [{"id": "AC-1", "format": "bdd", "text": "x"}]}, "format"),
        ({**SOURCE, "title": "   "}, "title"),
        ({**SOURCE, "key": "pay-1"}, "key"),
    ],
)
def test_bad_answers(data: dict[str, Any], message: str) -> None:
    with pytest.raises(StorySourceError, match=f"answer: .*{message}"):
        story_from_answer(data, origin="answer")


# --- files ------------------------------------------------------------------


def test_read_story_file(tmp_path: Path) -> None:
    path = tmp_path / "pay125.json"
    path.write_text(json.dumps(ANSWER))

    assert read_story_file(path, "PAY-125").readiness == "not_ready"
    assert read_story_file(path).key == "PAY-125"


@pytest.mark.parametrize(
    ("content", "key", "message"),
    [
        (json.dumps(ANSWER), "PAY-9", "holds PAY-125, not PAY-9"),
        (json.dumps(ANSWER), "pay", "looks like PAY-124"),
        ("{", None, "is not JSON"),
        ("[]", None, "is not a JSON object"),
    ],
)
def test_bad_files(tmp_path: Path, content: str, key: str | None, message: str) -> None:
    path = tmp_path / "story.json"
    path.write_text(content)

    with pytest.raises(StorySourceError, match=message):
        read_story_file(path, key)


def test_missing_and_oversized_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(StorySourceError, match="cannot read"):
        read_story_file(tmp_path / "none.json")

    path = tmp_path / "big.json"
    path.write_text(json.dumps(ANSWER))
    monkeypatch.setattr(definition, "MAX_ANSWER_BYTES", 100)
    with pytest.raises(StorySourceError, match="larger than"):
        read_story_file(path)


# --- the model --------------------------------------------------------------


def test_criterion_ids_are_unique() -> None:
    criterion = AcceptanceCriterion(id="AC-1", format="free", text="x")

    with pytest.raises(ValidationError, match="unique"):
        Story(key="PAY-1", title="t", criteria=(criterion, criterion))


def test_criteria_are_bounded() -> None:
    criteria = tuple(
        AcceptanceCriterion(id=f"AC-{n}", format="free", text="x") for n in range(1, 202)
    )

    with pytest.raises(ValidationError):
        Story(key="PAY-1", title="t", criteria=criteria)
