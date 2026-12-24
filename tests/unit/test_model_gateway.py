"""The organization's model gateway, read through DI Quality (qa_execution.model_gateway, AN14)."""

import base64
import json
from typing import Any

import httpx
import pytest

from qa_core.scenarios.assisting import AssistError
from qa_execution.model_gateway import (
    KEY_ORGANIZATION_VARIABLE,
    KEY_VARIABLE,
    GatewayLink,
    model_endpoint,
    organization_model,
)
from qa_execution.quality import QualitySettings, as_person

UPLOAD_TOKEN = "dqu_" + "A" * 43
SETTINGS = QualitySettings("https://quality.example.com/api/v1/executions", UPLOAD_TOKEN)
GATEWAY_TOKEN = "suite-gateway-token-0123"
KEY = "gw-key-0123456789"


def connection(**fields: Any) -> dict[str, Any]:
    return {
        "organization": "acme",
        "base_url": "https://gateway.acme.example/llm",
        "auth": "suite_token",
        "protocol": "anthropic",
        "default_model": "claude-opus-5-5",
        "fast_model": None,
        "updated_at": "2026-12-18T10:00:00Z",
        "updated_by": "Ada",
        **fields,
    }


class Quality:
    """A transport answering like DI Quality's GET /api/v1/model."""

    def __init__(self, answer: httpx.Response | Exception) -> None:
        self.answer = answer
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def ask(
        self, settings: QualitySettings = SETTINGS, env: dict[str, str] | None = None
    ) -> GatewayLink | None:
        return organization_model(settings, env or {}, transport=httpx.MockTransport(self))


def granted(**fields: Any) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "connection": connection(**fields),
            "gateway_token": {"access_token": GATEWAY_TOKEN, "expires_in": 280},
        },
    )


def test_the_address_sits_next_to_the_upload() -> None:
    assert model_endpoint(SETTINGS) == "https://quality.example.com/api/v1/model"


def test_a_suite_token_gateway() -> None:
    quality = Quality(granted())

    link = quality.ask()

    assert link == GatewayLink(
        "acme",
        "https://gateway.acme.example/llm",
        "anthropic",
        "claude-opus-5-5",
        "suite_token",
        GATEWAY_TOKEN,
    )
    assert link.host == "gateway.acme.example"
    assert GATEWAY_TOKEN not in repr(link)
    (sent,) = quality.requests
    assert sent.method == "GET"
    assert str(sent.url) == "https://quality.example.com/api/v1/model"
    assert sent.headers["authorization"] == f"Bearer {UPLOAD_TOKEN}"
    assert "x-quality-organization" not in sent.headers


def test_a_person_names_the_organization() -> None:
    quality = Quality(granted())
    person = as_person(
        QualitySettings(SETTINGS.endpoint, None, organization="acme"), "person-access"
    )

    quality.ask(person)

    (sent,) = quality.requests
    assert sent.headers["authorization"] == "Bearer person-access"
    assert sent.headers["x-quality-organization"] == "acme"


def test_an_app_key_gateway_takes_the_key_from_the_environment() -> None:
    answer = {"connection": connection(auth="app_key", protocol="openai", default_model="gpt-x")}

    link = Quality(httpx.Response(200, json=answer)).ask(env={KEY_VARIABLE: f" {KEY} "})

    assert link is not None
    assert (link.auth, link.protocol, link.model, link.credential) == (
        "app_key",
        "openai",
        "gpt-x",
        KEY,
    )
    with pytest.raises(AssistError, match=f"wants its own key: set {KEY_VARIABLE}"):
        Quality(httpx.Response(200, json=answer)).ask()


def test_no_gateway_is_none() -> None:
    answer = {"error": "the organization has no model connection", "organization": "acme"}
    assert Quality(httpx.Response(404, json=answer)).ask() is None


def test_a_404_of_an_older_service_stops() -> None:
    # Fastify's own 404 has an error too, but names no organization
    answer = {"message": "Route GET:/api/v1/model not found", "error": "Not Found"}
    with pytest.raises(AssistError, match=r"HTTP 404.*older than this qa"):
        Quality(httpx.Response(404, json=answer)).ask()


@pytest.mark.parametrize(
    ("status", "words"),
    [
        (401, "refused the upload token"),
        (403, "refused to read the organization's model"),
        (409, "refused to read the organization's model"),
        (429, "asks to wait"),
        (503, "cannot read the organization's model.*--assist is off until it can"),
    ],
)
def test_other_answers_stop_without_the_token(status: int, words: str) -> None:
    answer = httpx.Response(status, json={"error": f"no, {UPLOAD_TOKEN}"})

    with pytest.raises(AssistError, match=words) as raised:
        Quality(answer).ask()

    assert UPLOAD_TOKEN not in str(raised.value)
    assert f"HTTP {status}" in str(raised.value)


def test_a_person_refused_signs_in_again() -> None:
    person = as_person(SETTINGS, "person-access")
    with pytest.raises(AssistError, match=r"refused your sign-in.*run qa login again"):
        Quality(httpx.Response(401, json={"error": "expired"})).ask(person)


def test_an_unreachable_service_stops() -> None:
    with pytest.raises(AssistError, match=r"cannot reach DI Quality.*ConnectError"):
        Quality(httpx.ConnectError("down")).ask()


def test_no_credential_stops() -> None:
    with pytest.raises(AssistError, match="sign in with qa login"):
        Quality(granted()).ask(QualitySettings(SETTINGS.endpoint, None))


@pytest.mark.parametrize(
    ("fields", "name"),
    [
        ({"base_url": "https://gateway.acme.example/v1"}, "base_url"),
        ({"base_url": "http://gateway.acme.example"}, "base_url"),
        ({"base_url": "https://gateway.acme.example/llm?x=1"}, "base_url"),
        ({"auth": "password"}, "auth"),
        ({"protocol": "grpc"}, "protocol"),
        ({"default_model": "-bad"}, "default_model"),
        ({"organization": ""}, "organization"),
    ],
)
def test_an_answer_against_the_contract_stops(fields: dict[str, Any], name: str) -> None:
    with pytest.raises(AssistError, match=f"has a bad {name}"):
        Quality(granted(**fields)).ask()


def test_a_local_gateway_is_allowed() -> None:
    link = Quality(granted(base_url="http://localhost:4000")).ask()
    assert link is not None and link.base_url == "http://localhost:4000"


@pytest.mark.parametrize(
    ("fields", "words"),
    [
        ({"protocol": None}, "protocol is not known yet"),
        ({"default_model": None}, "no default model"),
    ],
)
def test_an_unfinished_connection_stops(fields: dict[str, Any], words: str) -> None:
    with pytest.raises(AssistError, match=f"{words}; an administrator finishes"):
        Quality(granted(**fields)).ask()


def test_a_suite_token_gateway_without_a_token_stops() -> None:
    answer = httpx.Response(200, json={"connection": connection()})
    with pytest.raises(AssistError, match="gave no token"):
        Quality(answer).ask()


# --- M4: whose QA_AI_GATEWAY_KEY it is (di-identity docs/plan-model-wielu-firm.md) ---

APP_KEY = {"connection": connection(auth="app_key", protocol="openai", default_model="gpt-x")}


def person_access(organizations: object) -> str:
    """A qa login access token whose ``organization`` claim is ``organizations`` (not signed)."""
    part = base64.urlsafe_b64encode(json.dumps({"organization": organizations}).encode())
    return f"e30.{part.rstrip(b'=').decode()}.sig"


def person(access: str, organization: str | None = None) -> QualitySettings:
    return as_person(QualitySettings(SETTINGS.endpoint, None, organization=organization), access)


def ask_key(settings: QualitySettings, **env: str) -> GatewayLink | None:
    return Quality(httpx.Response(200, json=APP_KEY)).ask(settings, {KEY_VARIABLE: KEY, **env})


def test_m4_a_person_in_one_organization_sends_the_key() -> None:
    claims: list[object] = [{"acme": {"resource_access": {}}}, ["acme"]]
    for claim in claims:
        link = ask_key(person(person_access(claim)))
        assert link is not None and link.credential == KEY


def test_m4_a_person_in_several_organizations_needs_the_key_organization() -> None:
    both = person(person_access({"acme": {}, "globex": {}}), organization="acme")

    with pytest.raises(AssistError) as refused:
        ask_key(both)

    assert f"set {KEY_ORGANIZATION_VARIABLE}=acme" in str(refused.value)
    assert "acme, globex" in str(refused.value)
    assert KEY not in str(refused.value)
    link = ask_key(both, **{KEY_ORGANIZATION_VARIABLE: " acme "})
    assert link is not None and link.credential == KEY


def test_m4_a_key_of_another_organization_is_never_sent() -> None:
    for settings in (SETTINGS, person(person_access(["acme"]))):
        with pytest.raises(AssistError, match=f"{KEY_VARIABLE} is for the organization globex"):
            ask_key(settings, **{KEY_ORGANIZATION_VARIABLE: "globex"})


def test_m4_a_key_organization_that_is_not_an_alias_stops() -> None:
    with pytest.raises(AssistError, match=f"{KEY_ORGANIZATION_VARIABLE} is not an organization"):
        ask_key(SETTINGS, **{KEY_ORGANIZATION_VARIABLE: "Acme Corp"})


def test_m4_a_sign_in_whose_organizations_cannot_be_read_counts_as_several() -> None:
    for access in ("person-access", person_access("acme"), person_access({})):
        with pytest.raises(AssistError, match=f"set {KEY_ORGANIZATION_VARIABLE}=acme"):
            ask_key(person(access))


def test_m4_an_upload_token_is_one_project_of_one_organization() -> None:
    link = ask_key(SETTINGS)
    assert link is not None and link.credential == KEY


def test_m4_a_suite_token_gateway_ignores_the_key_organization() -> None:
    link = Quality(granted()).ask(
        person(person_access({"acme": {}, "globex": {}}), organization="acme"),
        {KEY_VARIABLE: KEY, KEY_ORGANIZATION_VARIABLE: "globex"},
    )
    assert link is not None and link.credential == GATEWAY_TOKEN
