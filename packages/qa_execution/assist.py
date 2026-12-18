"""Ask Claude for negative and edge cases of a story (``qa scenario draft --assist``, step D5).

One request to the Anthropic Messages API with the official SDK, installed with
the ``assist`` extra (``qa-platform[assist]``): the core never needs it. The
answer is a structured output in ``RESPONSE_SCHEMA``'s shape; what it holds is
checked by ``qa_core.scenarios.assisting``. Credentials are the SDK's own:
``ANTHROPIC_API_KEY`` or an ``ant auth login`` profile. ``QA_ASSIST_MODEL``
names another model. A refusal, a cut-off answer or an API error stops the
draft with a message that never carries a credential.

When the organization names its own model gateway (``qa_execution.model_gateway``),
``request_gateway_answer()`` asks that gateway instead, in its protocol: Anthropic's
Messages API through the same SDK pointed at the gateway, or OpenAI's chat
completions over plain HTTP. The gateway gets the suite token DI Quality handed
out or ``QA_AI_GATEWAY_KEY``, never ``ANTHROPIC_API_KEY``. The model is the
connection's default unless ``QA_ASSIST_MODEL`` names another; the request
carries the structured output only, not Anthropic's effort or fallbacks, which a
gateway may not know.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import httpx

from qa_core.redaction import MASK
from qa_core.scenarios.assisting import RESPONSE_SCHEMA, AssistError, AssistRequest
from qa_execution.model_gateway import GatewayLink

if TYPE_CHECKING:
    import anthropic
    from anthropic.types.beta import BetaMessageParam, BetaOutputConfigParam

MODEL_VARIABLE = "QA_ASSIST_MODEL"
DEFAULT_MODEL = "claude-opus-5-5"
EFFORT: Literal["high"] = "high"
MAX_TOKENS = 16000
TIMEOUT_SECONDS = 300.0
FALLBACK_BETA = "server-side-fallback-2026-07-01"
INSTALL_HINT = "install it with the assist extra: uv tool install 'qa-platform[assist]'"


class Declined(AssistError):
    """The model declined the request (``stop_reason: refusal``)."""


class CutOff(AssistError):
    """The answer reached ``MAX_TOKENS`` (``stop_reason: max_tokens``)."""


@dataclass(frozen=True)
class AssistAnswer:
    text: str
    """JSON text in ``RESPONSE_SCHEMA``'s shape, not yet checked."""
    model: str
    """The model that answered, as the API names it."""
    input_tokens: int
    output_tokens: int


def model_from_env(env: Mapping[str, str], default: str = DEFAULT_MODEL) -> str:
    return env.get(MODEL_VARIABLE, "").strip() or default


def request_proposals(
    request: AssistRequest, *, model: str, client: "anthropic.Anthropic | None" = None
) -> str:
    """The model's answer: JSON text in ``RESPONSE_SCHEMA``'s shape, not yet checked."""
    return request_answer(request, model=model, client=client).text


def request_answer(
    request: AssistRequest, *, model: str, client: "anthropic.Anthropic | None" = None
) -> AssistAnswer:
    """The model's answer with the model that gave it and the tokens it took (evals/assist)."""
    try:
        import anthropic
    except ImportError:
        raise AssistError(f"--assist needs the Anthropic SDK; {INSTALL_HINT}") from None

    messages: list[BetaMessageParam] = [{"role": "user", "content": request.user}]
    output_config: BetaOutputConfigParam = {
        "effort": EFFORT,
        "format": {"type": "json_schema", "schema": RESPONSE_SCHEMA},
    }
    try:
        if client is None:
            client = anthropic.Anthropic(timeout=TIMEOUT_SECONDS)
        response = client.beta.messages.create(
            model=model,
            max_tokens=MAX_TOKENS,
            system=request.system,
            messages=messages,
            output_config=output_config,
            # a policy decline is retried on the model's default fallback, in the same call
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
    except anthropic.AuthenticationError:
        raise AssistError(
            "the Anthropic API refused the credentials; set ANTHROPIC_API_KEY or run "
            "`ant auth login`"
        ) from None
    except anthropic.RateLimitError:
        raise AssistError("the Anthropic API is rate limited; try again later") from None
    except anthropic.APIStatusError as error:
        raise AssistError(
            f"the Anthropic API answered {error.status_code}: {_detail(error)}"
        ) from None
    except anthropic.APIConnectionError:
        raise AssistError("cannot reach the Anthropic API") from None
    except anthropic.AnthropicError as error:
        # e.g. no credentials at all: the SDK's message names what to set, never a value
        raise AssistError(f"the Anthropic SDK failed: {type(error).__name__}") from None

    if response.stop_reason == "refusal":
        details = response.stop_details
        category = f" ({details.category})" if details is not None and details.category else ""
        raise Declined(f"the model declined to propose cases{category}")
    if response.stop_reason == "max_tokens":
        raise CutOff("the answer was cut off at its length limit")
    text = "".join(block.text for block in response.content if block.type == "text")
    if not text.strip():
        raise AssistError("the answer has no text")
    usage = response.usage
    return AssistAnswer(text, response.model, usage.input_tokens, usage.output_tokens)


def _detail(error: Any) -> str:
    body = getattr(error, "body", None)
    if isinstance(body, dict):
        inner = body.get("error")
        if isinstance(inner, dict) and isinstance(inner.get("message"), str):
            return " ".join(str(inner["message"]).split())[:200]
    return type(error).__name__


# --- The organization's gateway ----------------------------------------------

SCHEMA_NAME = "qa_assist_proposals"
DETAIL_LIMIT = 200


def request_gateway_answer(
    request: AssistRequest,
    link: GatewayLink,
    *,
    model: str,
    client: "anthropic.Anthropic | None" = None,
    transport: httpx.BaseTransport | None = None,
) -> AssistAnswer:
    """The answer of the organization's gateway, in its protocol."""
    if link.protocol == "anthropic":
        return _anthropic_gateway(request, link, model=model, client=client)
    return _openai_gateway(request, link, model=model, transport=transport)


def gateway_client(link: GatewayLink, **options: Any) -> "anthropic.Anthropic":
    """An SDK client for an Anthropic-protocol gateway (``options``: e.g. ``http_client``).

    Explicit credentials only, so the SDK never falls back to ``ANTHROPIC_API_KEY`` or a
    profile: a suite token goes as a bearer; an app key as a bearer and as ``x-api-key``.
    """
    try:
        import anthropic
    except ImportError:
        raise AssistError(f"--assist needs the Anthropic SDK; {INSTALL_HINT}") from None
    if link.auth == "app_key":
        return anthropic.Anthropic(
            base_url=link.base_url,
            api_key=link.credential,
            default_headers={
                "authorization": f"Bearer {link.credential}",
                "x-api-key": link.credential,
            },
            timeout=TIMEOUT_SECONDS,
            **options,
        )
    return anthropic.Anthropic(
        base_url=link.base_url, auth_token=link.credential, timeout=TIMEOUT_SECONDS, **options
    )


def _anthropic_gateway(
    request: AssistRequest, link: GatewayLink, *, model: str, client: "anthropic.Anthropic | None"
) -> AssistAnswer:
    try:
        import anthropic
    except ImportError:
        raise AssistError(f"--assist needs the Anthropic SDK; {INSTALL_HINT}") from None

    where = f"the organization's gateway ({link.host})"
    try:
        if client is None:
            client = gateway_client(link)
        response = client.messages.create(
            model=model,
            max_tokens=MAX_TOKENS,
            system=request.system,
            messages=[{"role": "user", "content": request.user}],
            output_config={"format": {"type": "json_schema", "schema": RESPONSE_SCHEMA}},
        )
    except anthropic.AuthenticationError:
        raise AssistError(f"{where} refused the credential") from None
    except anthropic.RateLimitError:
        raise AssistError(f"{where} is rate limited; try again later") from None
    except anthropic.APIStatusError as error:
        detail = _detail(error).replace(link.credential, MASK)
        raise AssistError(f"{where} answered {error.status_code}: {detail}") from None
    except anthropic.APIConnectionError:
        raise AssistError(f"cannot reach {where}") from None
    except anthropic.AnthropicError as error:
        raise AssistError(f"the Anthropic SDK failed: {type(error).__name__}") from None

    if response.stop_reason == "refusal":
        raise Declined("the model declined to propose cases")
    if response.stop_reason == "max_tokens":
        raise CutOff("the answer was cut off at its length limit")
    text = "".join(block.text for block in response.content if block.type == "text")
    if not text.strip():
        raise AssistError("the answer has no text")
    usage = response.usage
    return AssistAnswer(text, response.model, usage.input_tokens, usage.output_tokens)


def _openai_gateway(
    request: AssistRequest,
    link: GatewayLink,
    *,
    model: str,
    transport: httpx.BaseTransport | None,
) -> AssistAnswer:
    where = f"the organization's gateway ({link.host})"
    body = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "messages": [
            {"role": "system", "content": request.system},
            {"role": "user", "content": request.user},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": SCHEMA_NAME, "strict": True, "schema": RESPONSE_SCHEMA},
        },
    }
    headers = {"authorization": f"Bearer {link.credential}", "accept": "application/json"}
    try:
        with httpx.Client(
            timeout=TIMEOUT_SECONDS, follow_redirects=False, transport=transport
        ) as client:
            response = client.post(
                f"{link.base_url}/v1/chat/completions", json=body, headers=headers
            )
    except httpx.TransportError:
        raise AssistError(f"cannot reach {where}") from None
    status = response.status_code
    if status in (401, 403):
        raise AssistError(f"{where} refused the credential (HTTP {status})")
    if status == 429:
        raise AssistError(f"{where} is rate limited; try again later")
    if status != 200:
        detail = _http_detail(response).replace(link.credential, MASK)
        raise AssistError(f"{where} answered {status}: {detail}")
    try:
        value = response.json()
    except ValueError:
        value = None
    choices = value.get("choices") if isinstance(value, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices else None
    message = choice.get("message") if isinstance(choice, dict) else None
    if not isinstance(choice, dict) or not isinstance(message, dict):
        raise AssistError(f"{where} gave an answer without a message")
    finish = choice.get("finish_reason")
    if finish == "content_filter" or (
        isinstance(message.get("refusal"), str) and message["refusal"]
    ):
        raise Declined("the model declined to propose cases")
    if finish == "length":
        raise CutOff("the answer was cut off at its length limit")
    text = message.get("content")
    if not isinstance(text, str) or not text.strip():
        raise AssistError("the answer has no text")
    usage = value.get("usage") if isinstance(value, dict) else None
    tokens = usage if isinstance(usage, dict) else {}
    answered = value.get("model") if isinstance(value, dict) else None
    return AssistAnswer(
        text,
        answered if isinstance(answered, str) and answered else model,
        _count(tokens.get("prompt_tokens")),
        _count(tokens.get("completion_tokens")),
    )


def _count(value: Any) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


def _http_detail(response: httpx.Response) -> str:
    try:
        value = response.json()
    except ValueError:
        value = None
    error = value.get("error") if isinstance(value, dict) else None
    if isinstance(error, dict):
        error = error.get("message")
    text = error if isinstance(error, str) else response.reason_phrase or "error"
    return " ".join(text.split())[:DETAIL_LIMIT]
