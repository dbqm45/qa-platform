"""The request --assist makes to the Anthropic API, against a fake server (D5)."""

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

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
