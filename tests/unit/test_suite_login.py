"""qa login: the device authorization grant of the suite identity (qa_execution.suite_login).

A fake identity service (httpx.MockTransport) answers as Keycloak does: discovery, the device
endpoint with PKCE S256, the token endpoint's polling errors, refresh and revocation.
"""

import base64
import hashlib
import json
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from qa_execution import suite_login as sl

ISSUER = "https://id.example.test/realms/suite"
SUB = "6f1c2b9e-3a4d-4e5f-8a7b-9c0d1e2f3a4b"
ACCESS_TOKEN = "eyJ.person-access-token.sig"


def _b64(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def access_token(organization: Any) -> str:
    """An access token whose ``organization`` claim is this, as DI Identity gives it."""
    claims = {"iss": ISSUER, "sub": SUB, "aud": "di-quality", "organization": organization}
    return f"{_b64({'alg': 'RS256'})}.{_b64(claims)}.signature"


def roles(*names: str) -> dict[str, Any]:
    """What an organization holds in that claim: the person's roles in DI Quality there."""
    return {"resource_access": {"di-quality": {"roles": list(names)}}}


def id_token(issuer: str = ISSUER, **claims: Any) -> str:
    base = {
        "iss": issuer,
        "aud": "di-quality-cli",
        "azp": "di-quality-cli",
        "sub": SUB,
        "exp": int(time.time()) + 300,
        "name": "Ola Nowak",
    }
    return f"{_b64({'alg': 'RS256'})}.{_b64({**base, **claims})}.signature"


@dataclass
class FakeIdentity:
    """Keycloak's answers; ``polls``: the token endpoint's answers to the device grant."""

    polls: list[str] = field(default_factory=lambda: ["authorization_pending", "ok"])
    refresh_answer: str = "ok"
    claims: dict[str, Any] = field(default_factory=dict)
    discovery: dict[str, Any] = field(default_factory=dict)
    requests: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    refresh_token: str = "rt-1"
    issuer: str = ISSUER
    interval: int = 5
    challenge: str | None = None
    access_token: str = ACCESS_TOKEN
    device_error: str | None = None

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.requests.append((path, form))
        base = urlsplit(self.issuer).path
        if path == f"{base}/.well-known/openid-configuration":
            oidc = f"{self.issuer}/protocol/openid-connect"
            return httpx.Response(
                200,
                json={
                    "issuer": self.issuer,
                    "token_endpoint": f"{oidc}/token",
                    "device_authorization_endpoint": f"{oidc}/auth/device",
                    "revocation_endpoint": f"{oidc}/revoke",
                    **self.discovery,
                },
            )
        if path == f"{base}/protocol/openid-connect/auth/device":
            self.challenge = form.get("code_challenge")
            if self.device_error is not None:
                return httpx.Response(400, json={"error": self.device_error})
            return httpx.Response(
                200,
                json={
                    "device_code": "dc-1",
                    "user_code": "ABCD-EFGH",
                    "verification_uri": f"{self.issuer}/device",
                    "verification_uri_complete": f"{self.issuer}/device?user_code=ABCD-EFGH",
                    "expires_in": 600,
                    "interval": self.interval,
                },
            )
        if path == f"{base}/protocol/openid-connect/token":
            if form["grant_type"] == sl.DEVICE_GRANT:
                verifier = form.get("code_verifier", "")
                digest = hashlib.sha256(verifier.encode()).digest()
                if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != self.challenge:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                answer = self.polls.pop(0)
            else:
                answer = self.refresh_answer
            if answer != "ok":
                return httpx.Response(400, json={"error": answer})
            return httpx.Response(
                200,
                json={
                    "access_token": self.access_token,
                    "refresh_token": self.refresh_token,
                    "id_token": id_token(self.issuer, **self.claims),
                },
            )
        if path == f"{base}/protocol/openid-connect/revoke":
            return httpx.Response(200)
        return httpx.Response(404)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0
        self.waits: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds

    def __call__(self) -> float:
        return self.now


def _login(
    fake: FakeIdentity, clock: Clock | None = None, organization: str | None = None
) -> sl.Session:
    clock = clock or Clock()
    endpoints = sl.discover(ISSUER, transport=fake.transport())
    device = sl.start_device_login(
        endpoints, "di-quality-cli", organization=organization, transport=fake.transport()
    )
    return sl.wait_for_login(
        endpoints,
        "di-quality-cli",
        device,
        transport=fake.transport(),
        sleep=clock.sleep,
        clock=lambda: time.time() + (clock.now - 1_000_000.0),
    )


def _session(**fields: str) -> sl.Session:
    values = {
        "issuer": ISSUER,
        "client_id": "di-quality-cli",
        "sub": SUB,
        "name": "Ola Nowak",
        "refresh_token": "rt-1",
    }
    return sl.Session(**{**values, **fields})


# --- Configuration --------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"{ISSUER}/", ISSUER),
        ("http://localhost:8180/realms/suite", "http://localhost:8180/realms/suite"),
        ("http://127.0.0.1:8180/realms/suite", "http://127.0.0.1:8180/realms/suite"),
    ],
)
def test_issuer_is_https_or_local(text: str, expected: str) -> None:
    assert sl.issuer_url(text) == expected


@pytest.mark.parametrize(
    "text",
    ["http://id.example.test/realms/suite", "https://user:pw@id.example.test/r", "id.example.test"],
)
def test_issuer_is_refused(text: str) -> None:
    with pytest.raises(sl.LoginError, match="issuer"):
        sl.issuer_url(text)


def test_session_path(tmp_path: Path) -> None:
    assert sl.session_path({"XDG_CONFIG_HOME": str(tmp_path)}) == (
        tmp_path / "qa-platform" / "session.json"
    )
    assert sl.session_path({sl.SESSION_FILE_VARIABLE: str(tmp_path / "s.json")}) == (
        tmp_path / "s.json"
    )
    assert sl.session_path({"XDG_CONFIG_HOME": "relative"}).parts[-3:] == (
        ".config",
        "qa-platform",
        "session.json",
    )


def test_client_id_can_be_overridden() -> None:
    assert sl.client_id_from_env({}) == "di-quality-cli"
    assert sl.client_id_from_env({sl.CLIENT_ID_VARIABLE: "other"}) == "other"


# --- Discovery --------------------------------------------------------------------


def test_discovery_must_name_the_same_issuer() -> None:
    fake = FakeIdentity(discovery={"issuer": "https://evil.test/realms/suite"})
    with pytest.raises(sl.LoginError, match="calls itself"):
        sl.discover(ISSUER, transport=fake.transport())


def test_endpoints_must_be_on_the_issuers_host() -> None:
    fake = FakeIdentity(discovery={"token_endpoint": "https://evil.test/token"})
    with pytest.raises(sl.LoginError, match="another host"):
        sl.discover(ISSUER, transport=fake.transport())


def test_an_issuer_without_the_device_grant_is_explained() -> None:
    fake = FakeIdentity(discovery={"device_authorization_endpoint": None})
    with pytest.raises(sl.LoginError, match="device authorization"):
        sl.discover(ISSUER, transport=fake.transport())


# --- Signing in -------------------------------------------------------------------


def test_login_polls_until_confirmed_with_pkce() -> None:
    fake = FakeIdentity(polls=["authorization_pending", "slow_down", "ok"])
    clock = Clock()

    session = _login(fake, clock)

    assert session == _session()
    assert "rt-1" not in repr(session)
    assert clock.waits == [5, 5, 10]  # slow_down adds 5 seconds (RFC 8628 3.5)
    device_request = next(form for path, form in fake.requests if path.endswith("/auth/device"))
    assert device_request["code_challenge_method"] == "S256"
    assert device_request["scope"] == "openid organization:*"


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ("access_denied", "declined"),
        ("expired_token", "expired"),
        ("invalid_client", "invalid_client"),
    ],
)
def test_login_stops_on_a_final_answer(answer: str, message: str) -> None:
    with pytest.raises(sl.LoginError, match=message):
        _login(FakeIdentity(polls=["authorization_pending", answer]))


def test_login_gives_up_when_the_code_expires() -> None:
    fake = FakeIdentity(polls=["authorization_pending"] * 200)
    with pytest.raises(sl.LoginError, match="expired"):
        _login(fake)


def test_name_falls_back_to_the_username_then_the_id() -> None:
    fake = FakeIdentity(claims={"name": " ", "preferred_username": "ola"})
    assert _login(fake).name == "ola"
    fake = FakeIdentity(claims={"name": None})
    assert _login(fake).name == SUB


@pytest.mark.parametrize(
    ("claims", "message"),
    [
        ({"iss": "https://evil.test/realms/suite"}, "another issuer"),
        ({"aud": "di-decision"}, "another client"),
        ({"aud": ["di-quality-cli", "x"], "azp": "x"}, "another client"),
        ({"exp": int(time.time()) - 3600}, "expired"),
        ({"sub": ""}, "sub"),
    ],
)
def test_id_token_is_checked(claims: dict[str, Any], message: str) -> None:
    with pytest.raises(sl.LoginError, match=message):
        _login(FakeIdentity(claims=claims))


def test_id_token_that_is_not_a_jwt() -> None:
    with pytest.raises(sl.LoginError, match="not a JWT"):
        sl.id_token_claims("abc", issuer=ISSUER, client_id="c", now=0)


# --- Refreshing and signing out -------------------------------------------------------


def test_refresh_keeps_a_rotated_token() -> None:
    fake = FakeIdentity(refresh_token="rt-2")
    renewed = sl.refresh(_session(), transport=fake.transport())
    assert renewed == _session(refresh_token="rt-2")
    assert renewed.access_token == ACCESS_TOKEN
    token_request = next(form for path, form in fake.requests if path.endswith("/token"))
    assert token_request["grant_type"] == "refresh_token"
    assert token_request["client_id"] == "di-quality-cli"
    assert "scope" not in token_request  # the refresh keeps what the sign-in granted


def test_login_asks_for_the_organizations() -> None:
    fake = FakeIdentity()
    session = _login(fake)
    device_request = next(form for path, form in fake.requests if path.endswith("/auth/device"))
    assert device_request["scope"] == "openid organization:*"
    assert session.scope == "openid organization:*" and session.names_organizations()
    assert session.access_token == ACCESS_TOKEN
    assert ACCESS_TOKEN not in repr(session)


def test_login_to_one_organization_asks_for_it_alone(tmp_path: Path) -> None:
    fake = FakeIdentity(access_token=access_token({"acme": roles("editor")}))
    session = _login(fake, organization="acme")
    device_request = next(form for path, form in fake.requests if path.endswith("/auth/device"))
    assert device_request["scope"] == "openid organization:acme"
    assert session.organization() == "acme" and session.names_organizations()
    assert sl.organization_problem(session) is None

    path = tmp_path / "session.json"
    sl.save_session(path, session)
    stored = sl.load_session(path)
    assert stored is not None and stored.organization() == "acme"
    renewed = sl.refresh(stored, transport=fake.transport())
    assert renewed.organization() == "acme"
    assert "scope" not in fake.requests[-1][1]


def test_a_sign_in_to_all_organizations_works_in_none_of_them_by_name() -> None:
    assert _session().organization() is None
    assert _session(scope="openid").organization() is None
    assert sl.organization_problem(_session()) is None


@pytest.mark.parametrize("alias", ["*", "", "Acme", "acme globex", "acme offline_access", "-a"])
def test_an_organization_is_an_alias(alias: str) -> None:
    fake = FakeIdentity()
    with pytest.raises(sl.LoginError, match="not an organization's alias"):
        _login(fake, organization=alias)
    assert not [path for path, _ in fake.requests if path.endswith("/auth/device")]


def test_an_organization_the_identity_service_refuses() -> None:
    with pytest.raises(sl.LoginError, match=r"invalid_scope.*organization initech"):
        _login(FakeIdentity(device_error="invalid_scope"), organization="initech")


@pytest.mark.parametrize(
    ("token", "problem"),
    [
        (access_token({}), "gives you nothing in the organization acme"),
        (access_token(None), "gives you nothing in the organization acme"),
        (access_token({"globex": roles("editor")}), "gives you nothing in the organization acme"),
        (access_token({"acme": roles("viewer"), "globex": roles("admin")}), "more than"),
        (access_token({"acme": {"groups": []}}), "no role in DI Quality"),
        (access_token({"acme": roles("viewer")}), None),
        (access_token(["acme"]), "no role in DI Quality"),
        ("opaque", "cannot be read"),
        (None, "no access token"),
    ],
)
def test_the_token_must_be_for_the_chosen_organization_alone(
    token: str | None, problem: str | None
) -> None:
    session = sl.Session(
        ISSUER, "di-quality-cli", SUB, "Ola", "rt-1", "openid organization:acme", token
    )
    found = sl.organization_problem(session)
    assert (found is None) if problem is None else (found is not None and problem in found)
    assert token is None or token not in (found or "")


def test_a_session_from_an_older_qa_keeps_its_scope(tmp_path: Path) -> None:
    path = tmp_path / "session.json"
    sl.save_session(path, _session())
    data = json.loads(path.read_text())
    assert "access_token" not in data  # never stored
    del data["scope"]
    path.write_text(json.dumps(data))

    session = sl.load_session(path)
    assert session is not None and session.scope == "openid"
    assert not session.names_organizations()
    renewed = sl.refresh(session, transport=FakeIdentity().transport())
    assert renewed.scope == "openid"


def test_refresh_of_an_ended_session() -> None:
    fake = FakeIdentity(refresh_answer="invalid_grant")
    with pytest.raises(sl.SessionExpired, match="qa login"):
        sl.refresh(_session(), transport=fake.transport())


def test_refresh_for_another_person_is_refused() -> None:
    fake = FakeIdentity(claims={"sub": "someone-else"})
    with pytest.raises(sl.LoginError, match="another person"):
        sl.refresh(_session(), transport=fake.transport())


def test_revoke_sends_the_refresh_token() -> None:
    fake = FakeIdentity()
    assert sl.revoke(_session(), transport=fake.transport())
    path, form = fake.requests[-1]
    assert path.endswith("/revoke")
    assert form == {
        "token": "rt-1",
        "token_type_hint": "refresh_token",
        "client_id": "di-quality-cli",
    }


def test_revoke_without_the_service_is_false() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    assert not sl.revoke(_session(), transport=httpx.MockTransport(down))


# --- The session file -------------------------------------------------------------------


def test_session_file_is_private(tmp_path: Path) -> None:
    path = tmp_path / "config" / "qa-platform" / "session.json"

    sl.save_session(path, _session())

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert sl.load_session(path) == _session()
    assert [p.name for p in path.parent.iterdir()] == ["session.json"]  # no temporary left


def test_no_session_file(tmp_path: Path) -> None:
    assert sl.load_session(tmp_path / "missing.json") is None


def test_a_session_others_can_read_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "session.json"
    sl.save_session(path, _session())
    path.chmod(0o644)
    with pytest.raises(sl.LoginError, match="other users"):
        sl.load_session(path)


@pytest.mark.parametrize(
    "content", ["not json", "[]", json.dumps({"issuer": ISSUER}), json.dumps({"issuer": 1})]
)
def test_a_broken_session_file(tmp_path: Path, content: str) -> None:
    path = tmp_path / "session.json"
    path.write_text(content)
    path.chmod(0o600)
    with pytest.raises(sl.LoginError, match="not a qa session"):
        sl.load_session(path)


def test_remove_session(tmp_path: Path) -> None:
    path = tmp_path / "session.json"
    sl.save_session(path, _session())
    assert sl.remove_session(path)
    assert not sl.remove_session(path)


# --- started_by -----------------------------------------------------------------------


def test_no_session_means_no_started_by_and_nothing_to_say(tmp_path: Path) -> None:
    env = {sl.SESSION_FILE_VARIABLE: str(tmp_path / "session.json")}
    assert sl.current_actor(env, transport=FakeIdentity().transport()) == (None, None)


def test_a_signed_in_person_starts_the_run(tmp_path: Path) -> None:
    path = tmp_path / "session.json"
    sl.save_session(path, _session())
    fake = FakeIdentity(refresh_token="rt-2", claims={"name": "Ola N."})

    actor, note = sl.current_actor(
        {sl.SESSION_FILE_VARIABLE: str(path)}, transport=fake.transport()
    )

    assert (actor, note) == ({"name": "Ola N.", "id": SUB, "kind": "human"}, None)
    assert sl.load_session(path) == _session(refresh_token="rt-2", name="Ola N.")


def test_signed_in_gives_a_fresh_access_token(tmp_path: Path) -> None:
    path = tmp_path / "session.json"
    sl.save_session(path, _session())
    session, why = sl.signed_in(
        {sl.SESSION_FILE_VARIABLE: str(path)}, transport=FakeIdentity().transport()
    )
    assert why is None and session is not None and session.access_token == ACCESS_TOKEN


def test_an_ended_session_leaves_started_by_out_with_a_note(tmp_path: Path) -> None:
    path = tmp_path / "session.json"
    sl.save_session(path, _session())
    fake = FakeIdentity(refresh_answer="invalid_grant")

    actor, note = sl.current_actor(
        {sl.SESSION_FILE_VARIABLE: str(path)}, transport=fake.transport()
    )

    assert actor is None
    assert note == "started_by left out: the sign-in has expired; run qa login again"
