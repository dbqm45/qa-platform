"""`qa login` / `qa whoami` / `qa logout` against a local identity service."""

import json
import stat
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qa_cli.main import app
from tests.unit.test_suite_login import SUB, access_token, roles

runner = CliRunner()


@pytest.fixture
def session_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "config" / "qa-platform" / "session.json"
    monkeypatch.setenv("QA_SUITE_SESSION_FILE", str(path))
    return path


def test_login_whoami_logout(suite_identity: Any, session_file: Path) -> None:
    login = runner.invoke(app, ["login", "--issuer", suite_identity.issuer])

    assert login.exit_code == 0, login.output
    assert "enter the code ABCD-EFGH" in login.output
    assert f"Signed in as Ola Nowak at {suite_identity.issuer}." in login.output
    assert "rt-1" not in login.output
    assert stat.S_IMODE(session_file.stat().st_mode) == 0o600
    assert json.loads(session_file.read_text())["sub"] == SUB

    whoami = runner.invoke(app, ["whoami"])
    assert whoami.exit_code == 0, whoami.output
    assert whoami.output.strip() == f"Ola Nowak (suite id {SUB}) at {suite_identity.issuer}"

    logout = runner.invoke(app, ["logout"])
    assert logout.exit_code == 0, logout.output
    assert "Signed out." in logout.output
    assert not session_file.exists()
    assert suite_identity.requests[-1][0].endswith("/revoke")
    assert runner.invoke(app, ["logout"]).output.strip() == "Not signed in."


def test_login_takes_the_issuer_from_the_environment(
    suite_identity: Any, session_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QA_SUITE_ISSUER", suite_identity.issuer)
    assert runner.invoke(app, ["login"]).exit_code == 0
    assert session_file.exists()


def test_login_to_one_organization(suite_identity: Any, session_file: Path) -> None:
    suite_identity.access_token = access_token({"acme": roles("editor")})
    login = runner.invoke(
        app, ["login", "--issuer", suite_identity.issuer, "--organization", "acme"]
    )
    assert login.exit_code == 0, login.output
    assert (
        f"Signed in as Ola Nowak at {suite_identity.issuer}, in the organization acme."
        in login.output
    )
    assert json.loads(session_file.read_text())["scope"] == "openid organization:acme"
    assert suite_identity.access_token not in login.output + session_file.read_text()

    whoami = runner.invoke(app, ["whoami"])
    assert whoami.output.strip().endswith(f"at {suite_identity.issuer}, in the organization acme")

    # Without the option: all of them again.
    suite_identity.polls = ["ok"]
    assert runner.invoke(app, ["login"]).exit_code == 0
    assert json.loads(session_file.read_text())["scope"] == "openid organization:*"


def test_login_to_an_organization_that_gives_no_role_keeps_the_previous_sign_in(
    suite_identity: Any, session_file: Path
) -> None:
    assert runner.invoke(app, ["login", "--issuer", suite_identity.issuer]).exit_code == 0
    before = session_file.read_text()
    suite_identity.polls = ["ok"]
    suite_identity.refresh_token = "rt-new"
    suite_identity.access_token = access_token({})

    result = runner.invoke(app, ["login", "--organization", "globex"])

    assert result.exit_code == 1
    assert "gives you nothing in the organization globex" in result.stderr
    assert session_file.read_text() == before
    path, form = suite_identity.requests[-1]
    assert path.endswith("/revoke") and form["token"] == "rt-new", "the refused session is ended"


def test_login_refuses_what_is_not_an_alias(suite_identity: Any, session_file: Path) -> None:
    result = runner.invoke(
        app, ["login", "--issuer", suite_identity.issuer, "--organization", "Acme Inc"]
    )
    assert result.exit_code == 1
    assert "not an organization's alias" in result.stderr
    assert not session_file.exists()


def test_whoami_says_when_the_organization_is_gone(suite_identity: Any, session_file: Path) -> None:
    suite_identity.access_token = access_token({"acme": roles("editor")})
    runner.invoke(app, ["login", "--issuer", suite_identity.issuer, "--organization", "acme"])
    suite_identity.access_token = access_token({})
    result = runner.invoke(app, ["whoami"])
    assert result.exit_code == 0, "still signed in"
    assert "gives you nothing in the organization acme" in result.stderr


def test_login_needs_an_issuer(session_file: Path) -> None:
    result = runner.invoke(app, ["login"])
    assert result.exit_code == 1
    assert "give --issuer or set QA_SUITE_ISSUER" in result.stderr


def test_login_refuses_plain_http_elsewhere(session_file: Path) -> None:
    result = runner.invoke(app, ["login", "--issuer", "http://id.example.test/realms/suite"])
    assert result.exit_code == 1
    assert "https://" in result.stderr


def test_declined_login_keeps_nothing(suite_identity: Any, session_file: Path) -> None:
    suite_identity.polls = ["access_denied"]
    result = runner.invoke(app, ["login", "--issuer", suite_identity.issuer])
    assert result.exit_code == 1
    assert "declined" in result.stderr
    assert not session_file.exists()


def test_whoami_without_a_session(session_file: Path) -> None:
    result = runner.invoke(app, ["whoami"])
    assert result.exit_code == 1
    assert "Not signed in" in result.stderr


def test_whoami_after_the_session_ended(suite_identity: Any, session_file: Path) -> None:
    assert runner.invoke(app, ["login", "--issuer", suite_identity.issuer]).exit_code == 0
    suite_identity.refresh_answer = "invalid_grant"
    result = runner.invoke(app, ["whoami"])
    assert result.exit_code == 1
    assert "run qa login again" in result.stderr
