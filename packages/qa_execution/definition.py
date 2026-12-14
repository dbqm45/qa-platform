"""Read a story and its acceptance criteria from DI Definition, or from a file (step D2).

``GET <QA_DEFINITION_URL>/api/items/<KEY>`` (``/api/w/<workspace>/items/<KEY>``
with ``QA_DEFINITION_WORKSPACE``) answers ``{item, source, ...}``: ``item`` is
DI Definition's analysis (readiness, blocking issues), ``source`` the story
itself with ``acScenarios`` (``AC-n``, format, Given/When/Then, text). Where
DI Definition asks for a token, ``QA_DEFINITION_TOKEN`` is sent as
``Authorization: Bearer`` (its ``CI_READ_TOKEN``, or a machine token).

Offline, the same answer saved to a file is read instead (``--file``); a bare
``source`` object works too, without readiness.

The address is https (http only on this machine), redirects are not followed
and the answer is limited in size and time. The token never appears in a
message.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from pydantic import ValidationError

from qa_schemas.story import Story

URL_VARIABLE = "QA_DEFINITION_URL"
TOKEN_VARIABLE = "QA_DEFINITION_TOKEN"
WORKSPACE_VARIABLE = "QA_DEFINITION_WORKSPACE"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

REQUEST_TIMEOUT_SECONDS = 15.0
MAX_ANSWER_BYTES = 5 * 1024 * 1024
DETAIL_LIMIT = 200

_KEY = re.compile(r"^[A-Z][A-Z0-9]+-[0-9]+$")
_WORKSPACE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_MASK = "********"


class StorySourceError(Exception):
    """The story cannot be read; the message says why, never with the token."""


@dataclass(frozen=True)
class DefinitionSettings:
    url: str
    """The server's address, without ``/api``."""
    token: str | None = None
    workspace: str | None = None

    def item_url(self, key: str) -> str:
        scope = f"/api/w/{quote(self.workspace, safe='')}" if self.workspace else "/api"
        return f"{self.url}{scope}/items/{quote(key, safe='')}"


def settings_from_env(env: Mapping[str, str]) -> DefinitionSettings:
    url = env.get(URL_VARIABLE, "").strip().rstrip("/")
    if not url:
        raise StorySourceError(
            f"set {URL_VARIABLE} to DI Definition's address, or read the story from a file "
            "with --file"
        )
    parts = urlsplit(url)
    local = parts.scheme == "http" and parts.hostname in LOCAL_HOSTS
    if not (parts.scheme == "https" or local) or not parts.hostname:
        raise StorySourceError(f"{URL_VARIABLE} must be an https:// URL (http only for localhost)")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise StorySourceError(f"{URL_VARIABLE} must be a plain address, without user, ? or #")
    if parts.path.rstrip("/").endswith("/api"):
        raise StorySourceError(f"{URL_VARIABLE} is the server's address, without /api")
    workspace = env.get(WORKSPACE_VARIABLE, "").strip() or None
    if workspace is not None and not _WORKSPACE.fullmatch(workspace):
        raise StorySourceError(f"{WORKSPACE_VARIABLE} must be a workspace id like team-a")
    token = env.get(TOKEN_VARIABLE, "").strip() or None
    return DefinitionSettings(url, token, workspace)


def check_key(key: str) -> str:
    if not _KEY.fullmatch(key):
        raise StorySourceError(f"a story key looks like PAY-124, not {key!r}")
    return key


def fetch_story(
    key: str, settings: DefinitionSettings, *, transport: httpx.BaseTransport | None = None
) -> Story:
    """The story ``key`` as DI Definition sees it now."""
    check_key(key)
    url = settings.item_url(key)
    headers = {"accept": "application/json"}
    if settings.token:
        headers["authorization"] = f"Bearer {settings.token}"
    try:
        with (
            httpx.Client(
                timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False, transport=transport
            ) as client,
            client.stream("GET", url, headers=headers) as response,
        ):
            body = _limited_body(response)
            status = response.status_code
    except httpx.TimeoutException:
        raise StorySourceError(f"DI Definition did not answer in time ({url})") from None
    except httpx.HTTPError as error:
        raise StorySourceError(
            f"cannot reach DI Definition ({url}): {type(error).__name__}"
        ) from None
    if status == 401:
        hint = "is not accepted" if settings.token else "is not set"
        raise StorySourceError(f"DI Definition wants a token: {TOKEN_VARIABLE} {hint} (HTTP 401)")
    if status == 403:
        raise StorySourceError(f"DI Definition refused the token for {key} (HTTP 403)")
    if status == 404:
        detail = _detail(body, settings) or f": no work item {key}"
        raise StorySourceError(f"DI Definition answered HTTP 404{detail}")
    if status != 200:
        raise StorySourceError(f"DI Definition answered HTTP {status}{_detail(body, settings)}")
    try:
        data = json.loads(body)
    except ValueError:
        raise StorySourceError("DI Definition's answer is not JSON") from None
    story = story_from_answer(data, origin="DI Definition's answer")
    if story.key != key:
        raise StorySourceError(f"DI Definition answered with {story.key} instead of {key}")
    return story


def read_story_file(path: Path, key: str | None = None) -> Story:
    """A story saved from DI Definition's answer (or its ``source`` alone)."""
    try:
        if path.stat().st_size > MAX_ANSWER_BYTES:
            raise StorySourceError(f"{path} is larger than {MAX_ANSWER_BYTES // 1024 // 1024} MB")
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise StorySourceError(f"cannot read {path}: {error.strerror or error}") from None
    except ValueError:
        raise StorySourceError(f"{path} is not JSON") from None
    story = story_from_answer(data, origin=str(path))
    if key is not None and story.key != check_key(key):
        raise StorySourceError(f"{path} holds {story.key}, not {key}")
    return story


def story_from_answer(data: Any, *, origin: str) -> Story:
    """The story in DI Definition's ``GET /api/items/:key`` answer, or in a bare ``source``."""
    if not isinstance(data, dict):
        raise StorySourceError(f"{origin} is not a JSON object")
    if "source" in data or "item" in data:
        item, source = data.get("item"), data.get("source")
        if not isinstance(source, dict):
            raise StorySourceError(
                f"{origin} has no source (the story itself); DI Definition gives it for work "
                "items it read from Jira or a repository"
            )
        if item is not None and not isinstance(item, dict):
            raise StorySourceError(f"{origin}: item must be an object")
    else:
        item, source = None, data
    try:
        return _story(source, item or {})
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise StorySourceError(f"{origin}: {where}: {first['msg']}") from None
    except (TypeError, KeyError) as error:
        raise StorySourceError(f"{origin}: unexpected shape ({error})") from None


def _story(source: dict[str, Any], item: dict[str, Any]) -> Story:
    scenarios = source.get("acScenarios")
    if scenarios is not None and not isinstance(scenarios, list):
        raise TypeError("acScenarios must be a list")
    texts = source.get("acceptanceCriteria") or ()
    unnumbered = [str(t) for t in texts if str(t).strip()] if scenarios is None else []
    return Story.model_validate(
        {
            "key": source.get("key") or item.get("key"),
            "title": source.get("title") or item.get("title"),
            "type": source.get("type") or item.get("type"),
            "url": source.get("url") or item.get("url"),
            "readiness": item.get("readiness"),
            "blocking": item.get("blockingIssues") or [],
            "criteria": [
                {
                    "id": s["id"],
                    "format": s["format"],
                    "text": s["text"],
                    "given": s.get("given") or [],
                    "when": s.get("when"),
                    "then": s.get("then") or [],
                }
                for s in scenarios or []
            ],
            "unnumbered": unnumbered,
        }
    )


def _limited_body(response: httpx.Response) -> bytes:
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > MAX_ANSWER_BYTES:
            raise StorySourceError(
                f"DI Definition's answer is larger than {MAX_ANSWER_BYTES // 1024 // 1024} MB"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _detail(body: bytes, settings: DefinitionSettings) -> str:
    """The server's own error text (problem+json ``detail``/``title``), short and masked."""
    try:
        data = json.loads(body)
        text = data.get("detail") or data.get("title") or data.get("message") or ""
    except (ValueError, AttributeError):
        text = ""
    text = " ".join(str(text).split())[:DETAIL_LIMIT]
    if settings.token:
        text = text.replace(settings.token, _MASK)
    return f": {text}" if text else ""
