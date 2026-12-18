"""The request --assist makes to the Anthropic API, against a fake server (D5)."""

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import httpx
import httpx2
import pytest

from qa_core.scenarios.assisting import RESPONSE_SCHEMA, AssistError, AssistRequest
from qa_execution.assist import (
    DEFAULT_MODEL,
    FALLBACK_BETA,
    MODEL_VARIABLE,
    model_from_env,
    request_proposals,
)

if TYPE_CHECKING:
    # Imported only where a test runs: tests/integration/test_vertical_slice.py checks that
    # the whole flow runs without an LLM client, so collecting this file must not load one.
    import anthropic

    from qa_execution.model_gateway import GatewayLink

KEY = "sk-ant-test-0123456789"
REQUEST = AssistRequest(system="the rules", user='{"story": {}}')
ANSWER = '{"proposals": []}'


def message(**fields: Any) -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": DEFAULT_MODEL,
        "content": [{"type": "text", "text": ANSWER}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 5},
        **fields,
    }


class Api:
    def __init__(self, status: int = 200, body: dict[str, Any] | None = None) -> None:
        self.status = status
        self.body = body if body is not None else message()
        self.requests: list[httpx2.Request] = []

    def client(self) -> "anthropic.Anthropic":
        import anthropic

        handler: Callable[[httpx2.Request], httpx2.Response] = self.handle
        return anthropic.Anthropic(
            api_key=KEY,
            max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        )

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return httpx2.Response(self.status, json=self.body)


def test_one_request_with_a_structured_output_and_fallbacks() -> None:
    api = Api()

    assert request_proposals(REQUEST, model=DEFAULT_MODEL, client=api.client()) == ANSWER

    (sent,) = api.requests
    assert sent.url.path == "/v1/messages"
    assert FALLBACK_BETA in sent.headers["anthropic-beta"]
    body = json.loads(sent.content)
    assert body["model"] == "claude-opus-5-5"
    assert body["system"] == "the rules"
    assert body["messages"] == [{"role": "user", "content": '{"story": {}}'}]
    assert body["output_config"] == {
        "effort": "high",
        "format": {"type": "json_schema", "schema": RESPONSE_SCHEMA},
    }
    assert body["fallbacks"] == "default"
    assert "thinking" not in body  # adaptive by default


def test_the_model_can_be_named() -> None:
    assert model_from_env({}) == DEFAULT_MODEL
    assert model_from_env({MODEL_VARIABLE: " claude-sonnet-5-5 "}) == "claude-sonnet-5-5"


@pytest.mark.parametrize(
    ("body", "message_text"),
    [
        (
            message(
                content=[],
                stop_reason="refusal",
                stop_details={"type": "refusal", "category": "cyber", "explanation": "no"},
            ),
            r"the model declined to propose cases \(cyber\)",
        ),
        (message(stop_reason="max_tokens"), "cut off at its length limit"),
        (message(content=[]), "the answer has no text"),
    ],
)
def test_an_answer_that_cannot_be_used_is_an_error(body: dict[str, Any], message_text: str) -> None:
    with pytest.raises(AssistError, match=message_text):
        request_proposals(REQUEST, model=DEFAULT_MODEL, client=Api(body=body).client())


@pytest.mark.parametrize(
    ("status", "message_text"),
    [
        (401, "refused the credentials; set ANTHROPIC_API_KEY"),
        (429, "rate limited"),
        (400, "answered 400: model: bad"),
        (529, "answered 529"),
    ],
)
def test_api_errors_never_carry_the_key(status: int, message_text: str) -> None:
    body = {"type": "error", "error": {"type": "invalid_request_error", "message": "model:  bad"}}

    with pytest.raises(AssistError, match=message_text) as error:
        request_proposals(REQUEST, model=DEFAULT_MODEL, client=Api(status, body).client())

    assert KEY not in str(error.value)


# --- The organization's gateway (AN14) ------------------------------------------

GATEWAY_TOKEN = "suite-gateway-token-0123"
GATEWAY_KEY = "gw-key-0123456789"


def link(protocol: str = "anthropic", auth: str = "suite_token") -> "GatewayLink":
    from qa_execution.model_gateway import GatewayLink

    return GatewayLink(
        "acme",
        "https://gateway.acme.example/llm",
        protocol,  # type: ignore[arg-type]
        "org-default",
        auth,  # type: ignore[arg-type]
        GATEWAY_KEY if auth == "app_key" else GATEWAY_TOKEN,
    )


def gateway_client(api: Api, target: "GatewayLink") -> "anthropic.Anthropic":
    from qa_execution.assist import gateway_client as build

    handler: Callable[[httpx2.Request], httpx2.Response] = api.handle
    return build(
        target, max_retries=0, http_client=httpx2.Client(transport=httpx2.MockTransport(handler))
    )


def test_an_anthropic_gateway_gets_the_suite_token_and_no_anthropic_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qa_execution.assist import request_gateway_answer

    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    api = Api(body=message(model="org-default"))
    target = link()

    answer = request_gateway_answer(
        REQUEST, target, model="org-default", client=gateway_client(api, target)
    )

    assert (answer.text, answer.model) == (ANSWER, "org-default")
    (sent,) = api.requests
    assert str(sent.url) == "https://gateway.acme.example/llm/v1/messages"
    assert sent.headers["authorization"] == f"Bearer {GATEWAY_TOKEN}"
    assert "x-api-key" not in sent.headers
    assert "anthropic-beta" not in sent.headers
    body = json.loads(sent.content)
    assert body["model"] == "org-default"
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": RESPONSE_SCHEMA}}
    assert "fallbacks" not in body


def test_an_anthropic_gateway_with_an_app_key_gets_it_both_ways() -> None:
    from qa_execution.assist import request_gateway_answer

    api = Api()
    target = link(auth="app_key")

    request_gateway_answer(REQUEST, target, model="org-default", client=gateway_client(api, target))

    (sent,) = api.requests
    assert sent.headers["authorization"] == f"Bearer {GATEWAY_KEY}"
    assert sent.headers["x-api-key"] == GATEWAY_KEY


def test_an_anthropic_gateway_refusal_and_errors() -> None:
    from qa_execution.assist import Declined, request_gateway_answer

    target = link()
    declined = Api(body=message(stop_reason="refusal"))
    with pytest.raises(Declined):
        request_gateway_answer(REQUEST, target, model="m", client=gateway_client(declined, target))
    for status, words in ((401, "refused the credential"), (500, "answered 500")):
        api = Api(status, {"type": "error", "error": {"type": "x", "message": GATEWAY_TOKEN}})
        with pytest.raises(AssistError, match=words) as raised:
            request_gateway_answer(REQUEST, target, model="m", client=gateway_client(api, target))
        assert GATEWAY_TOKEN not in str(raised.value)
        assert "gateway.acme.example" in str(raised.value)


class OpenAiGateway:
    def __init__(self, status: int = 200, body: dict[str, Any] | None = None) -> None:
        self.status = status
        self.body = body if body is not None else completion()
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body)


def completion(
    content: str | None = ANSWER, refusal: str | None = None, **choice: Any
) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "model": "org-default-2026",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content, "refusal": refusal},
                "finish_reason": "stop",
                **choice,
            }
        ],
        "usage": {"prompt_tokens": 12, "completion_tokens": 7},
    }


def ask_openai(gateway: OpenAiGateway, auth: str = "suite_token") -> Any:
    from qa_execution.assist import request_gateway_answer

    return request_gateway_answer(
        REQUEST,
        link("openai", auth),
        model="org-default",
        transport=httpx.MockTransport(gateway),
    )


def test_an_openai_gateway_gets_chat_completions_with_a_strict_schema() -> None:
    gateway = OpenAiGateway()

    answer = ask_openai(gateway)

    assert (answer.text, answer.model, answer.input_tokens, answer.output_tokens) == (
        ANSWER,
        "org-default-2026",
        12,
        7,
    )
    (sent,) = gateway.requests
    assert str(sent.url) == "https://gateway.acme.example/llm/v1/chat/completions"
    assert sent.headers["authorization"] == f"Bearer {GATEWAY_TOKEN}"
    body = json.loads(sent.content)
    assert body["model"] == "org-default"
    assert body["messages"] == [
        {"role": "system", "content": "the rules"},
        {"role": "user", "content": '{"story": {}}'},
    ]
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "qa_assist_proposals", "strict": True, "schema": RESPONSE_SCHEMA},
    }


@pytest.mark.parametrize(
    ("gateway", "error", "words"),
    [
        (OpenAiGateway(body=completion(finish_reason="content_filter")), "Declined", "declined"),
        (OpenAiGateway(body=completion(None, refusal="no")), "Declined", "declined"),
        (OpenAiGateway(body=completion(finish_reason="length")), "CutOff", "cut off"),
        (OpenAiGateway(body=completion("  ")), "AssistError", "has no text"),
        (OpenAiGateway(body={"choices": []}), "AssistError", "without a message"),
        (
            OpenAiGateway(401, {"error": {"message": "bad"}}),
            "AssistError",
            "refused the credential",
        ),
        (OpenAiGateway(429, {}), "AssistError", "rate limited"),
        (
            OpenAiGateway(502, {"error": {"message": f"upstream said {GATEWAY_TOKEN}"}}),
            "AssistError",
            "answered 502: upstream said",
        ),
    ],
)
def test_an_openai_gateway_answer_that_cannot_be_used(
    gateway: OpenAiGateway, error: str, words: str
) -> None:
    from qa_execution import assist

    with pytest.raises(getattr(assist, error), match=words) as raised:
        ask_openai(gateway)

    assert GATEWAY_TOKEN not in str(raised.value)


def test_an_unreachable_openai_gateway() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    from qa_execution.assist import request_gateway_answer

    with pytest.raises(AssistError, match=r"cannot reach the organization's gateway"):
        request_gateway_answer(
            REQUEST, link("openai"), model="m", transport=httpx.MockTransport(down)
        )
