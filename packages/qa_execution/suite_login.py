"""Sign a person in to the suite's identity service (DI Identity) for ``qa``.

``qa login`` uses the OAuth 2.0 Device Authorization Grant (RFC 8628): the
command shows a short code, the person confirms it in any browser (Google
through DI Identity, no password here), and the command polls the token
endpoint until they do. It works over SSH and needs no local web server.

What is kept, in ``$XDG_CONFIG_HOME/qa-platform/session.json`` (directory
0700, file 0600; ``QA_SUITE_SESSION_FILE`` overrides the path): the issuer,
the client id, the person's ``sub`` and name, the scope asked for and the
refresh token. No token is ever printed, and the access token is never stored.
Before a run's result is sent the session is refreshed; only a session that
refreshes gives ``started_by``, and its fresh access token is what DI Quality
takes a run with when ``QA_QUALITY_TOKEN`` is not set. Since 0.2.5 the sign-in
asks for ``organization:*`` too (DI Quality needs the person's roles in each
organization); an older session has only ``openid`` and is told to sign in again
before it can upload. ``qa login --organization <alias>`` asks for one
organization alone (``organization:<alias>``): its tokens name no other, so DI
Quality can put a run nowhere else. That is checked on the access token after the
sign-in and before each use (``organization_problem()``); DI Quality checks the
token itself.

The ID token is read without checking its signature: it comes straight from
the issuer's token endpoint over TLS (OpenID Connect Core 3.1.3.7), and its
``iss``, ``aud``/``azp`` and ``exp`` are checked. The issuer must be https
(http only for localhost). Nothing here is needed in CI: without a session
``qa test`` sends results as before, without ``started_by``.
"""

import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

ISSUER_VARIABLE = "QA_SUITE_ISSUER"
CLIENT_ID_VARIABLE = "QA_SUITE_CLIENT_ID"
SESSION_FILE_VARIABLE = "QA_SUITE_SESSION_FILE"
DEFAULT_CLIENT_ID = "di-quality-cli"
SCOPE = "openid organization:*"
OLD_SCOPE = "openid"
"""The scope of a session from qa before 0.2.5 (no ``scope`` in its file)."""
ORGANIZATIONS_SCOPE = "organization:*"
ORGANIZATION_SCOPE_PREFIX = "organization:"
ORGANIZATION_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
"""An organization's alias in the suite, as DI Quality checks it."""
QUALITY_AUDIENCE = "di-quality"
"""DI Quality's client in DI Identity: its roles are the ones the token holds for it."""
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

REQUEST_TIMEOUT_SECONDS = 10.0
DEFAULT_INTERVAL_SECONDS = 5
SLOW_DOWN_SECONDS = 5
"""RFC 8628 3.5: after ``slow_down`` wait this much longer between polls."""
CLOCK_SKEW_SECONDS = 60
MAX_NAME = 200


class LoginError(Exception):
    """Signing in, refreshing or reading the session failed; the message says why."""


class SessionExpired(LoginError):
    """The identity service no longer accepts the session: ``qa login`` again."""


@dataclass(frozen=True)
class Endpoints:
    issuer: str
    token: str
    device: str
    revocation: str | None = None


@dataclass(frozen=True)
class DeviceCode:
    device_code: str = field(repr=False)
    user_code: str
    verification_uri: str
    verification_uri_complete: str | None
    expires_in: int
    interval: int
    code_verifier: str = field(repr=False, default="")
    """PKCE (RFC 7636, S256): DI Identity asks every public client for it, this grant too."""
    scope: str = SCOPE


@dataclass(frozen=True)
class Session:
    issuer: str
    client_id: str
    sub: str
    name: str
    refresh_token: str = field(repr=False)
    scope: str = SCOPE
    access_token: str | None = field(default=None, repr=False, compare=False)
    """From the token endpoint's last answer; short-lived, never written to the session file."""

    def actor(self) -> dict[str, str]:
        """The contract's ``actor`` of this person (``started_by``)."""
        return {"name": self.name, "id": self.sub, "kind": "human"}

    def names_organizations(self) -> bool:
        """Whether its tokens carry the person's roles in their organizations, or in one."""
        return any(s.startswith(ORGANIZATION_SCOPE_PREFIX) for s in self.scope.split())

    def organization(self) -> str | None:
        """The one organization the person signed in to (``--organization``); None: all theirs."""
        for part in self.scope.split():
            if part.startswith(ORGANIZATION_SCOPE_PREFIX) and part != ORGANIZATIONS_SCOPE:
                return part.removeprefix(ORGANIZATION_SCOPE_PREFIX)
        return None


# --- Configuration ------------------------------------------------------------


def issuer_url(text: str) -> str:
    """The issuer without a trailing slash; https, or http for localhost only."""
    url = text.strip().rstrip("/")
    parts = urlsplit(url)
    if parts.username or parts.password or parts.query or parts.fragment or not parts.hostname:
        raise LoginError(
            f"the issuer must be a plain URL like https://id.example.com/realms/suite, not {text!r}"
        )
    if parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOCAL_HOSTS):
        return url
    raise LoginError("the issuer must be an https:// URL (http:// only for localhost)")


def client_id_from_env(env: Mapping[str, str]) -> str:
    return env.get(CLIENT_ID_VARIABLE, "").strip() or DEFAULT_CLIENT_ID


def session_path(env: Mapping[str, str]) -> Path:
    """Where the session is kept: the override, else the XDG config directory."""
    override = env.get(SESSION_FILE_VARIABLE, "").strip()
    if override:
        return Path(override).expanduser()
    base = env.get("XDG_CONFIG_HOME", "").strip()
    config = Path(base) if base and Path(base).is_absolute() else Path.home() / ".config"
    return config / "qa-platform" / "session.json"


# --- The identity service --------------------------------------------------------


def _client(transport: httpx.BaseTransport | None) -> httpx.Client:
    return httpx.Client(
        timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False, transport=transport
    )


def _json(response: httpx.Response, what: str) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise LoginError(f"{what}: HTTP {response.status_code}, not a JSON object")
    return body


def _same_origin_url(value: object, issuer: str, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise LoginError(f"the identity service does not offer {what}")
    url, base = urlsplit(value), urlsplit(issuer)
    if (url.scheme, url.netloc) != (base.scheme, base.netloc):
        raise LoginError(f"the identity service's {what} is on another host ({url.netloc})")
    return value


def discover(issuer: str, *, transport: httpx.BaseTransport | None = None) -> Endpoints:
    """The endpoints of ``<issuer>/.well-known/openid-configuration``, on the issuer's host."""
    try:
        with _client(transport) as client:
            response = client.get(f"{issuer}/.well-known/openid-configuration")
    except httpx.TransportError as error:
        raise LoginError(
            f"cannot reach the identity service at {issuer} ({type(error).__name__})"
        ) from None
    if response.status_code != 200:
        raise LoginError(f"{issuer} is not an OpenID Connect issuer (HTTP {response.status_code})")
    config = _json(response, "the issuer's configuration")
    if config.get("issuer") != issuer:
        raise LoginError(
            f"the identity service calls itself {config.get('issuer')!r}, not {issuer!r}"
        )
    revocation = config.get("revocation_endpoint")
    return Endpoints(
        issuer=issuer,
        token=_same_origin_url(config.get("token_endpoint"), issuer, "a token endpoint"),
        device=_same_origin_url(
            config.get("device_authorization_endpoint"),
            issuer,
            "sign-in with a code (device authorization)",
        ),
        revocation=_same_origin_url(revocation, issuer, "a revocation endpoint")
        if revocation
        else None,
    )


def login_scope(organization: str | None) -> str:
    """What the sign-in asks for: the roles in one organization, or in all the person's."""
    if organization is None:
        return SCOPE
    if not ORGANIZATION_PATTERN.fullmatch(organization):
        raise LoginError(
            f"{organization!r} is not an organization's alias (lower-case letters, digits and -)"
        )
    return f"openid {ORGANIZATION_SCOPE_PREFIX}{organization}"


def start_device_login(
    endpoints: Endpoints,
    client_id: str,
    *,
    organization: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> DeviceCode:
    """Ask for a code the person confirms in the browser (RFC 8628 3.1), with PKCE S256."""
    scope = login_scope(organization)
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    form = {
        "client_id": client_id,
        "scope": scope,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    try:
        with _client(transport) as client:
            response = client.post(endpoints.device, data=form)
    except httpx.TransportError as error:
        raise LoginError(f"cannot reach the identity service ({type(error).__name__})") from None
    body = _json(response, "device authorization")
    if response.status_code != 200:
        named = f"; is the organization {organization} right?" if organization is not None else ""
        raise LoginError(
            f"the identity service refused to start a sign-in: {_oauth_error(body)}{named}"
        )
    try:
        device_code, user_code, uri = (
            body["device_code"],
            body["user_code"],
            body["verification_uri"],
        )
        expires_in = int(body["expires_in"])
        interval = int(body.get("interval", DEFAULT_INTERVAL_SECONDS))
    except (KeyError, TypeError, ValueError):
        raise LoginError(
            "the identity service's device authorization answer is incomplete"
        ) from None
    complete = body.get("verification_uri_complete")
    if not all(isinstance(v, str) and v for v in (device_code, user_code, uri)):
        raise LoginError("the identity service's device authorization answer is incomplete")
    return DeviceCode(
        device_code=device_code,
        user_code=user_code,
        verification_uri=uri,
        verification_uri_complete=complete if isinstance(complete, str) and complete else None,
        expires_in=expires_in,
        interval=max(interval, 1),
        code_verifier=verifier,
        scope=scope,
    )


def wait_for_login(
    endpoints: Endpoints,
    client_id: str,
    device: DeviceCode,
    *,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
) -> Session:
    """Poll the token endpoint until the person confirms the code (RFC 8628 3.4, 3.5)."""
    deadline = clock() + device.expires_in
    interval = device.interval
    with _client(transport) as client:
        while True:
            sleep(interval)
            if clock() > deadline:
                raise LoginError("the code expired before it was confirmed; run qa login again")
            form = {
                "grant_type": DEVICE_GRANT,
                "device_code": device.device_code,
                "client_id": client_id,
                "code_verifier": device.code_verifier,
            }
            try:
                response = client.post(endpoints.token, data=form)
            except httpx.TransportError:
                interval += SLOW_DOWN_SECONDS  # RFC 8628 3.5: back off on a connection timeout
                continue
            body = _json(response, "the token endpoint")
            if response.status_code == 200:
                return _session(endpoints.issuer, client_id, body, clock, scope=device.scope)
            error = body.get("error")
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                interval += SLOW_DOWN_SECONDS
                continue
            if error == "access_denied":
                raise LoginError("the sign-in was declined in the browser")
            if error == "expired_token":
                raise LoginError("the code expired before it was confirmed; run qa login again")
            raise LoginError(f"the sign-in failed: {_oauth_error(body)}")


def refresh(
    session: Session,
    *,
    transport: httpx.BaseTransport | None = None,
    clock: Callable[[], float] = time.time,
) -> Session:
    """A fresh session, proving the identity service still accepts this one."""
    endpoints = discover(session.issuer, transport=transport)
    # No scope: the refresh keeps what the sign-in granted (RFC 6749 6), so a session from
    # before 0.2.5 still refreshes for started_by.
    form = {
        "grant_type": "refresh_token",
        "refresh_token": session.refresh_token,
        "client_id": session.client_id,
    }
    try:
        with _client(transport) as client:
            response = client.post(endpoints.token, data=form)
    except httpx.TransportError as error:
        raise LoginError(f"cannot reach the identity service ({type(error).__name__})") from None
    body = _json(response, "the token endpoint")
    if response.status_code != 200:
        if body.get("error") == "invalid_grant":
            raise SessionExpired("the sign-in has expired; run qa login again")
        raise LoginError(f"the identity service refused the session: {_oauth_error(body)}")
    renewed = _session(
        session.issuer,
        session.client_id,
        body,
        clock,
        refresh_token=session.refresh_token,
        scope=session.scope,
    )
    if renewed.sub != session.sub:
        raise LoginError("the identity service answered for another person; run qa login again")
    return renewed


def revoke(session: Session, *, transport: httpx.BaseTransport | None = None) -> bool:
    """Ask the identity service to end the session (RFC 7009); False when it could not be asked."""
    try:
        endpoints = discover(session.issuer, transport=transport)
        if endpoints.revocation is None:
            return False
        with _client(transport) as client:
            response = client.post(
                endpoints.revocation,
                data={
                    "token": session.refresh_token,
                    "token_type_hint": "refresh_token",
                    "client_id": session.client_id,
                },
            )
    except (LoginError, httpx.TransportError):
        return False
    return response.status_code == 200


def _oauth_error(body: Mapping[str, Any]) -> str:
    error = body.get("error")
    description = body.get("error_description")
    text = str(error) if isinstance(error, str) else "unknown error"
    if isinstance(description, str) and description:
        text += f" ({' '.join(description.split())[:200]})"
    return text


def _session(
    issuer: str,
    client_id: str,
    body: Mapping[str, Any],
    clock: Callable[[], float],
    *,
    refresh_token: str | None = None,
    scope: str = SCOPE,
) -> Session:
    token = body.get("refresh_token") or refresh_token
    if not isinstance(token, str) or not token:
        raise LoginError("the identity service gave no refresh token")
    id_token = body.get("id_token")
    if not isinstance(id_token, str):
        raise LoginError("the identity service gave no ID token (is the scope openid allowed?)")
    claims = id_token_claims(id_token, issuer=issuer, client_id=client_id, now=clock())
    name = next(
        (
            v
            for k in ("name", "preferred_username")
            if isinstance(v := claims.get(k), str) and v.strip()
        ),
        claims["sub"],
    )
    access = body.get("access_token")
    return Session(
        issuer,
        client_id,
        claims["sub"],
        " ".join(name.split())[:MAX_NAME],
        token,
        scope,
        access if isinstance(access, str) and access else None,
    )


def organization_problem(session: Session) -> str | None:
    """Why the session cannot work in the one organization it was signed in to; None when it can.

    The access token must give a role in DI Quality there and name no other organization, so
    that a run can go nowhere else. Read, not verified: DI Quality verifies it.
    """
    chosen = session.organization()
    if chosen is None:
        return None
    if session.access_token is None:
        return "the identity service gave no access token; run qa login again"
    try:
        claim = _jwt_claims(session.access_token, "access token").get("organization")
    except LoginError as error:
        return str(error)
    organizations = set(claim) if isinstance(claim, dict | list) else set()
    if chosen not in organizations:
        return (
            f"the identity service gives you nothing in the organization {chosen}: check its "
            "alias, or ask its administrator for a role in DI Quality"
        )
    if organizations != {chosen}:
        return f"the identity service gives more than the organization {chosen}; run qa login again"
    if not _quality_roles(claim, chosen):
        return f"you have no role in DI Quality in the organization {chosen}; ask its administrator"
    return None


def access_token_organizations(access_token: str) -> frozenset[str] | None:
    """The organizations an access token from qa login names; None when it cannot be told.

    Read, not verified (DI Quality verifies it): qa uses it only to decide not to send
    something, never to send it somewhere.
    """
    try:
        claim = _jwt_claims(access_token, "access token").get("organization")
    except LoginError:
        return None
    if isinstance(claim, dict):
        names = list(claim)
    elif isinstance(claim, list):
        names = claim
    else:
        return None
    found = frozenset(n for n in names if isinstance(n, str) and ORGANIZATION_PATTERN.fullmatch(n))
    return found or None


def _quality_roles(claim: Any, organization: str) -> list[Any]:
    """``organization.<alias>.resource_access.di-quality.roles`` of an access token."""
    value = claim
    for key in (organization, "resource_access", QUALITY_AUDIENCE, "roles"):
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, list) else []


def _jwt_claims(token: str, what: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise LoginError(f"the {what} cannot be read: it is not a JWT")
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded))
    except (binascii.Error, ValueError):
        raise LoginError(f"the {what} cannot be read") from None
    if not isinstance(claims, dict):
        raise LoginError(f"the {what} cannot be read")
    return claims


def id_token_claims(id_token: str, *, issuer: str, client_id: str, now: float) -> dict[str, Any]:
    """The claims of an ID token from the token endpoint; iss, aud/azp, exp and sub checked."""
    claims = _jwt_claims(id_token, "ID token")
    if claims.get("iss") != issuer:
        raise LoginError("the ID token is from another issuer")
    audience = claims.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    if client_id not in audiences or (len(audiences) > 1 and claims.get("azp") != client_id):
        raise LoginError("the ID token is for another client")
    expires = claims.get("exp")
    if not isinstance(expires, int | float) or expires + CLOCK_SKEW_SECONDS < now:
        raise LoginError("the ID token has expired")
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise LoginError("the ID token names no person (sub)")
    return claims


# --- The session file -----------------------------------------------------------


def save_session(path: Path, session: Session) -> None:
    """Write the session readable by its owner only (directory 0700, file 0600), atomically."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = {
        "issuer": session.issuer,
        "client_id": session.client_id,
        "sub": session.sub,
        "name": session.name,
        "refresh_token": session.refresh_token,
        "scope": session.scope,
    }
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".session-", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
            handle.write("\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def load_session(path: Path) -> Session | None:
    """The stored session, None when there is none; LoginError when it cannot be trusted."""
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        return None
    if os.name == "posix" and mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise LoginError(f"{path} can be read by other users; run qa logout, then qa login")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        session = Session(
            issuer=issuer_url(data["issuer"]),
            client_id=data["client_id"],
            sub=data["sub"],
            name=data["name"],
            refresh_token=data["refresh_token"],
            scope=data.get("scope", OLD_SCOPE),
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise LoginError(f"{path} is not a qa session; run qa logout, then qa login") from None
    if not all(
        isinstance(v, str) and v
        for v in (
            session.client_id,
            session.sub,
            session.name,
            session.refresh_token,
            session.scope,
        )
    ):
        raise LoginError(f"{path} is not a qa session; run qa logout, then qa login")
    return session


def remove_session(path: Path) -> bool:
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


# --- Who started a run -------------------------------------------------------------


def signed_in(
    env: Mapping[str, str], *, transport: httpx.BaseTransport | None = None
) -> tuple[Session | None, str | None]:
    """``(session, None)``, refreshed and with a fresh access token, else ``(None, why)``.

    No session at all is ``(None, None)``: nothing to say (CI, or a person who never signed in).
    """
    path = session_path(env)
    try:
        session = load_session(path)
        if session is None:
            return None, None
        renewed = refresh(session, transport=transport)
        if renewed.refresh_token != session.refresh_token or renewed.name != session.name:
            save_session(path, renewed)
    except LoginError as error:
        return None, str(error)
    except OSError as error:
        return None, f"cannot read or write {path} ({error.strerror})"
    return renewed, None


def current_actor(
    env: Mapping[str, str], *, transport: httpx.BaseTransport | None = None
) -> tuple[dict[str, str] | None, str | None]:
    """``(started_by, None)`` for a signed-in person whose session refreshes, else (None, why)."""
    session, why = signed_in(env, transport=transport)
    if session is None:
        return None, f"started_by left out: {why}" if why else None
    return session.actor(), None
