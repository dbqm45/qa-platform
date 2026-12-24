"""``qa login`` / ``qa whoami`` / ``qa logout``: the suite's identity service (DI Identity)."""

import os
from pathlib import Path
from typing import Annotated

import typer

from qa_execution.suite_login import (
    ISSUER_VARIABLE,
    LoginError,
    Session,
    client_id_from_env,
    discover,
    issuer_url,
    load_session,
    login_scope,
    organization_problem,
    refresh,
    remove_session,
    revoke,
    save_session,
    session_path,
    start_device_login,
    wait_for_login,
)

EXIT_ERROR = 1

IssuerOption = Annotated[
    str | None,
    typer.Option(
        "--issuer",
        help="The suite's issuer, e.g. https://id.example.com/realms/suite. "
        f"Default: {ISSUER_VARIABLE}, else the issuer of the current session.",
    ),
]

OrganizationOption = Annotated[
    str | None,
    typer.Option(
        "--organization",
        help="Sign in to one organization (its alias in the suite, e.g. acme): your runs then go "
        "to its projects only. Default: all your organizations.",
    ),
]


def _where(session: Session) -> str:
    organization = session.organization()
    return f", in the organization {organization}" if organization is not None else ""


def _stored(path: Path) -> Session | None:
    try:
        return load_session(path)
    except LoginError:
        return None


def login_command(issuer: IssuerOption = None, organization: OrganizationOption = None) -> None:
    """Sign in to the suite with a code confirmed in the browser (no password here).

    Your name and suite id then go to pdi with each test run you start (started_by),
    and without QA_QUALITY_TOKEN qa test sends the run to DI Quality in your name.
    With --organization the sign-in is for that organization alone; sign in again to
    change it. Not needed in CI.
    """
    path = session_path(os.environ)
    previous = _stored(path)
    chosen = (
        issuer
        or os.environ.get(ISSUER_VARIABLE, "").strip()
        or (previous.issuer if previous else "")
    )
    if not chosen:
        typer.echo(f"Error: give --issuer or set {ISSUER_VARIABLE}", err=True)
        raise typer.Exit(EXIT_ERROR)
    client_id = client_id_from_env(os.environ)
    try:
        login_scope(organization)  # a bad alias is refused before anything is asked
        endpoints = discover(issuer_url(chosen))
        device = start_device_login(endpoints, client_id, organization=organization)
        typer.echo(f"Open {device.verification_uri} and enter the code {device.user_code}")
        if device.verification_uri_complete:
            typer.echo(f"(or open {device.verification_uri_complete})")
        minutes = device.expires_in // 60 or 1
        typer.echo(f"Waiting for the confirmation (the code is valid for {minutes} min)...")
        session = wait_for_login(endpoints, client_id, device)
        problem = organization_problem(session)
        if problem is not None:
            revoke(session)  # not kept, so ended there too; the previous sign-in stays
            raise LoginError(problem)
        save_session(path, session)
    except LoginError as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    except OSError as error:
        typer.echo(f"Error: cannot write {path} ({error.strerror})", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    if previous is not None and previous.refresh_token != session.refresh_token:
        revoke(previous)
    typer.echo(f"Signed in as {session.name} at {session.issuer}{_where(session)}.")


def whoami_command() -> None:
    """Show who is signed in, after checking the session with the identity service."""
    path = session_path(os.environ)
    try:
        session = load_session(path)
        if session is None:
            typer.echo("Not signed in (qa login).", err=True)
            raise typer.Exit(EXIT_ERROR)
        renewed = refresh(session)
        if renewed != session:
            save_session(path, renewed)
    except LoginError as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    except OSError as error:
        typer.echo(f"Error: cannot write {path} ({error.strerror})", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    typer.echo(f"{renewed.name} (suite id {renewed.sub}) at {renewed.issuer}{_where(renewed)}")
    problem = organization_problem(renewed)
    if problem is not None:
        typer.echo(f"note: {problem}", err=True)


def logout_command() -> None:
    """Sign out: end the session at the identity service and delete it from this computer."""
    path = session_path(os.environ)
    session = _stored(path)
    revoked = revoke(session) if session is not None else False
    try:
        removed = remove_session(path)
    except OSError as error:
        typer.echo(f"Error: cannot delete {path} ({error.strerror})", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    if not removed:
        typer.echo("Not signed in.")
        return
    if session is not None and not revoked:
        typer.echo(
            "Note: the identity service could not be told; the session ends there on its own.",
            err=True,
        )
    typer.echo("Signed out.")
