"""The organization's model gateway for ``--assist``, read through DI Quality (AN14, decision DS5).

An organization of the suite may name its own model gateway in DI Identity; then
``--assist`` asks that gateway and never Anthropic directly. ``qa`` holds no
secret of the suite, so it asks DI Quality, with the credential it uploads runs
with (``QA_QUALITY_TOKEN``, or the person signed in with ``qa login`` and
``QA_QUALITY_ORG``):

    GET <QA_QUALITY_URL>/api/v1/model
    authorization: Bearer <token>

- ``200 { connection, gateway_token? }``: the gateway's address, how it
  authenticates, its protocol (``anthropic`` or ``openai``) and its default
  model. For ``auth: suite_token`` DI Quality adds a short-lived suite token for
  the gateway; for ``auth: app_key`` the key is ``QA_AI_GATEWAY_KEY``.
  The key is sent only where it can belong (decision M4 of dbqm45/di-identity
  ``docs/plan-model-wielu-firm.md``): to the organization
  ``QA_AI_GATEWAY_KEY_ORGANIZATION`` names; without it, only when the credential
  is of one organization (an upload token, which is one project's, or a sign-in
  whose token names one organization). A person in several organizations names
  the key's organization, so one company's key never reaches another's gateway.
- ``404``: the organization has no gateway; ``--assist`` asks Anthropic as before.
- anything else (DI Quality or DI Identity unreachable, a refusal): ``--assist``
  stops. Not knowing the organization's choice never sends a story elsewhere.

Only the connection passes through DI Quality: the story goes from ``qa`` to the
gateway. No token or key ever appears in messages, output or logs.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from qa_core.redaction import MASK
from qa_core.scenarios.assisting import AssistError
from qa_execution.quality import (
    API_PATH,
    ORGANIZATION_HEADER,
    URL_VARIABLE,
    QualitySettings,
)
from qa_execution.suite_login import ORGANIZATION_PATTERN, access_token_organizations

MODEL_PATH = "/api/v1/model"
KEY_VARIABLE = "QA_AI_GATEWAY_KEY"
KEY_ORGANIZATION_VARIABLE = "QA_AI_GATEWAY_KEY_ORGANIZATION"
REQUEST_TIMEOUT_SECONDS = 15.0
DETAIL_LIMIT = 200

BASE_URL_PATTERN = re.compile(
    r"^(?!.*/v1$)(https://[A-Za-z0-9.-]+(:[0-9]{1,5})?"
    r"|http://(localhost|127\.0\.0\.1|\[::1\])(:[0-9]{1,5})?)(/[A-Za-z0-9._~-]+)*$"
)
"""The contract's ``model-connection`` base URL: https, or http on this machine; no ``/v1``."""
MODEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]*$")
MODEL_MAX_LENGTH = 200

Protocol = Literal["anthropic", "openai"]


@dataclass(frozen=True)
class GatewayLink:
    """How to ask the organization's gateway; ``credential`` is a suite token or the app key."""

    organization: str
    base_url: str
    protocol: Protocol
    model: str
    """The connection's default model."""
    auth: Literal["suite_token", "app_key"]
    credential: str = field(repr=False)

    @property
    def host(self) -> str:
        return urlsplit(self.base_url).netloc


def model_endpoint(settings: QualitySettings) -> str:
    """``<QA_QUALITY_URL>/api/v1/model``, next to the upload address."""
    return settings.endpoint.removesuffix(API_PATH) + MODEL_PATH


def organization_model(
    settings: QualitySettings,
    env: Mapping[str, str],
    *,
    transport: httpx.BaseTransport | None = None,
) -> GatewayLink | None:
    """The organization's gateway; None when it has none; AssistError when it cannot be told."""
    token = settings.token
    if token is None:
        raise AssistError(
            "no credential for DI Quality: sign in with qa login, or set QA_QUALITY_TOKEN"
        )
    headers = {"authorization": f"Bearer {token}", "accept": "application/json"}
    if settings.person and settings.organization is not None:
        headers[ORGANIZATION_HEADER] = settings.organization
    try:
        with httpx.Client(
            timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False, transport=transport
        ) as client:
            response = client.get(model_endpoint(settings), headers=headers)
    except httpx.TransportError as error:
        raise AssistError(
            f"cannot reach DI Quality ({URL_VARIABLE}) to read the organization's model "
            f"({type(error).__name__}); --assist is off until it can"
        ) from None
    status = response.status_code
    if status == 404 and _names_organization(response):
        return None
    if status != 200:
        raise AssistError(_refusal(status, _detail(response, token), person=settings.person))
    try:
        body = response.json()
    except ValueError:
        body = None
    return _link(body, env, settings)


def _link(body: Any, env: Mapping[str, str], settings: QualitySettings) -> GatewayLink:
    if not isinstance(body, dict) or not isinstance(body.get("connection"), dict):
        raise AssistError("DI Quality's answer about the organization's model has no connection")
    connection: dict[str, Any] = body["connection"]
    organization = connection.get("organization")
    base_url = connection.get("base_url")
    auth = connection.get("auth")
    protocol = connection.get("protocol")
    model = connection.get("default_model")
    if not isinstance(organization, str) or not organization:
        raise _bad("organization")
    if not isinstance(base_url, str) or not BASE_URL_PATTERN.fullmatch(base_url):
        raise _bad("base_url")
    if auth not in ("suite_token", "app_key"):
        raise _bad("auth")
    if protocol not in ("anthropic", "openai", None):
        raise _bad("protocol")
    if model is not None and not _is_model(model):
        raise _bad("default_model")
    if protocol is None or model is None:
        missing = (
            "the gateway's protocol is not known yet" if protocol is None else "no default model"
        )
        raise AssistError(
            f"the organization {organization} has a model gateway, but {missing}; an "
            "administrator finishes the connection in DI Identity's console"
        )
    if auth == "suite_token":
        grant = body.get("gateway_token")
        credential = grant.get("access_token") if isinstance(grant, dict) else None
        if not isinstance(credential, str) or not credential:
            raise AssistError("DI Quality gave no token for the organization's gateway")
    else:
        _check_key_organization(organization, env, settings)
        credential = env.get(KEY_VARIABLE, "").strip()
        if not credential:
            raise AssistError(
                f"the organization's gateway ({urlsplit(base_url).netloc}) wants its own key: "
                f"set {KEY_VARIABLE}"
            )
    return GatewayLink(organization, base_url, protocol, model, auth, credential)


def _check_key_organization(
    organization: str, env: Mapping[str, str], settings: QualitySettings
) -> None:
    """AssistError unless ``QA_AI_GATEWAY_KEY`` may go to ``organization``'s gateway (M4)."""
    named = env.get(KEY_ORGANIZATION_VARIABLE, "").strip()
    if named:
        if not ORGANIZATION_PATTERN.fullmatch(named):
            raise AssistError(
                f"{KEY_ORGANIZATION_VARIABLE} is not an organization's alias "
                "(lower-case letters, digits and -)"
            )
        if named != organization:
            raise AssistError(
                f"{KEY_VARIABLE} is for the organization {named}, and this run is in "
                f"{organization}: the key is not sent to another organization's gateway"
            )
        return
    if not settings.person:
        return
    theirs = access_token_organizations(settings.token or "")
    if theirs is not None and theirs == {organization}:
        return
    where = (
        f"you are signed in to several organizations ({', '.join(sorted(theirs))})"
        if theirs
        else "qa cannot read which organizations your sign-in is for"
    )
    raise AssistError(
        f"{where}, so it cannot tell whose {KEY_VARIABLE} is: if it is the key of "
        f"{organization}'s gateway, set {KEY_ORGANIZATION_VARIABLE}={organization}"
    )


def _is_model(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= MODEL_MAX_LENGTH
        and MODEL_PATTERN.fullmatch(value) is not None
    )


def _bad(name: str) -> AssistError:
    return AssistError(f"DI Quality's answer about the organization's model has a bad {name}")


def _refusal(status: int, detail: str, *, person: bool) -> str:
    what = "the organization's model"
    if status == 401 and person:
        return f"DI Quality refused your sign-in (HTTP 401{detail}); run qa login again"
    if status == 401:
        return f"DI Quality refused the upload token (HTTP 401{detail})"
    if status == 404:
        return f"DI Quality cannot tell {what} (HTTP 404{detail}); it may be older than this qa"
    if status == 429:
        return f"DI Quality asks to wait before reading {what} again (HTTP 429{detail})"
    if status >= 500:
        return (
            f"DI Quality cannot read {what} (HTTP {status}{detail}); --assist is off until it can"
        )
    return f"DI Quality refused to read {what} (HTTP {status}{detail})"


def _names_organization(response: httpx.Response) -> bool:
    """DI Quality's own 404 names the organization; a 404 of an older DI Quality does not."""
    try:
        value = response.json()
    except ValueError:
        return False
    return isinstance(value, dict) and isinstance(value.get("organization"), str)


def _error(response: httpx.Response) -> str | None:
    try:
        value = response.json()
    except ValueError:
        return None
    error = value.get("error") if isinstance(value, dict) else None
    return error if isinstance(error, str) else None


def _detail(response: httpx.Response, token: str) -> str:
    text = _error(response) or response.text
    text = " ".join(text.split())[:DETAIL_LIMIT].replace(token, MASK)
    return f": {text}" if text else ""
