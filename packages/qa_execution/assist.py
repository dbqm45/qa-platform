"""Ask Claude for negative and edge cases of a story (``qa scenario draft --assist``, step D5).

One request to the Anthropic Messages API with the official SDK, installed with
the ``assist`` extra (``qa-platform[assist]``): the core never needs it. The
answer is a structured output in ``RESPONSE_SCHEMA``'s shape; what it holds is
checked by ``qa_core.scenarios.assisting``. Credentials are the SDK's own:
``ANTHROPIC_API_KEY`` or an ``ant auth login`` profile. ``QA_ASSIST_MODEL``
names another model. A refusal, a cut-off answer or an API error stops the
draft with a message that never carries a credential.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal

from qa_core.scenarios.assisting import RESPONSE_SCHEMA, AssistError, AssistRequest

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


def model_from_env(env: Mapping[str, str]) -> str:
    return env.get(MODEL_VARIABLE, "").strip() or DEFAULT_MODEL


def request_proposals(
    request: AssistRequest, *, model: str, client: "anthropic.Anthropic | None" = None
) -> str:
    """The model's answer: JSON text in ``RESPONSE_SCHEMA``'s shape, not yet checked."""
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
        raise AssistError(f"the model declined to propose cases{category}")
    if response.stop_reason == "max_tokens":
        raise AssistError("the answer was cut off at its length limit")
    text = "".join(block.text for block in response.content if block.type == "text")
    if not text.strip():
        raise AssistError("the answer has no text")
    return text


def _detail(error: Any) -> str:
    body = getattr(error, "body", None)
    if isinstance(body, dict):
        inner = body.get("error")
        if isinstance(inner, dict) and isinstance(inner.get("message"), str):
            return " ".join(str(inner["message"]).split())[:200]
    return type(error).__name__
