"""`qa login` / `qa whoami` / `qa logout` against a local identity service."""

import json
import stat
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qa_cli.main import app
from tests.unit.test_suite_login import SUB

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
