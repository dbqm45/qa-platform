"""Entry point of the ``qa`` command."""

import difflib
import os
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import date
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Annotated

import typer
from typer.exceptions import TyperException

from qa_cli.login import login_command, logout_command, whoami_command
from qa_core import __version__
from qa_core.config import CONFIG_FILENAME, ConfigError, load_config
from qa_core.config_edit import ConfigEditError, add_environment, add_repository
from qa_core.files import write_text_atomically
from qa_core.init import InitError, initialize_project
from qa_core.scenarios.assisting import (
    AssistError,
    AssistMode,
    assist_choice,
    assist_request,
    check_proposals,
    parse_proposals,
)
from qa_core.scenarios.compilation import source_step_key
from qa_core.scenarios.drafting import (
    Automate,
    DraftScenario,
    check_draft,
    draft_scenario,
    render_feature,
)
from qa_core.scenarios.service import (
    compile_project,
    specifications_dir,
    validate_project,
    write_specifications,
)
from qa_core.scenarios.sources import LocalFileSource
from qa_core.scenarios.syncing import Decision, SyncItem, apply_sync, plan_sync
from qa_core.steps.registry import StepRegistry
from qa_core.storage import StorageError
from qa_execution.assist import model_from_env, request_gateway_answer, request_proposals
from qa_execution.builtin import builtin_adapters, builtin_registry
from qa_execution.definition import (
    StorySourceError,
    check_key,
    fetch_story,
    read_story_file,
)
from qa_execution.definition import settings_from_env as definition_settings
from qa_execution.fingerprint import differences as fingerprint_differences
from qa_execution.history import ExecutionNotFoundError, list_executions, show_execution
from qa_execution.model_gateway import GatewayLink, organization_model
from qa_execution.pdi import (
    EVENTS_URL_VARIABLE,
    SECRET_VARIABLE,
    ContractViolation,
    PdiSettings,
    Publication,
    PublishError,
    PublishOptions,
    option_problem,
    publish_execution,
    publish_report,
    settings_from_env,
)
from qa_execution.quality import (
    SIGN_IN_HINT,
    TOKEN_VARIABLE,
    URL_VARIABLE,
    QualitySettings,
    Upload,
    UploadError,
    as_person,
    upload_execution,
    upload_report,
)
from qa_execution.quality import settings_from_env as quality_settings_from_env
from qa_execution.rerun import NothingToRerunError, rerun_execution
from qa_execution.service import SpecificationRun, TestRun, TestRunError, run_scenario
from qa_execution.suite_login import Session, organization_problem, signed_in
from qa_execution.summary import summarize
from qa_reporting.junit import SuiteInput, render_junit
from qa_reporting.summary import all_ok, render_markdown, render_text
from qa_schemas.compilation import CompiledSpecification
from qa_schemas.enums import (
    CompilationStatus,
    ExecutionMode,
    ExecutionStatus,
    IssueSeverity,
    TestCategory,
)
from qa_schemas.project import Project
from qa_schemas.results import ExecutionReport, TestResult
from qa_schemas.story import Story
from qa_schemas.summary import RunSummary

app = typer.Typer(
    name="qa",
    help="Local-first, deterministic QA automation platform.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)

project_app = typer.Typer(help="Inspect and edit the project configuration.", no_args_is_help=True)
repo_app = typer.Typer(
    help="Manage repositories of the application under test.", no_args_is_help=True
)
env_app = typer.Typer(help="Manage target environments.", no_args_is_help=True)
scenario_app = typer.Typer(help="Validate and compile scenarios.", no_args_is_help=True)
app.add_typer(project_app, name="project")
app.add_typer(scenario_app, name="scenario")
execution_app = typer.Typer(
    help="Inspect past executions and send their results to pdi and DI Quality.",
    no_args_is_help=True,
)
app.add_typer(execution_app, name="execution")
story_app = typer.Typer(
    help="Read stories and their acceptance criteria from DI Definition.", no_args_is_help=True
)
app.add_typer(story_app, name="story")
app.command("login")(login_command)
app.command("whoami")(whoami_command)
app.command("logout")(logout_command)
project_app.add_typer(repo_app, name="repo")
project_app.add_typer(env_app, name="env")

EXIT_ERROR = 1
EXIT_INTERRUPTED = 130  # 128 + SIGINT, as shells report it
DEBUG_VARIABLE = "QA_DEBUG"

ConfigOption = Annotated[
    Path, typer.Option("--config", "-c", help="Path to the project configuration file.")
]

# --- Sending results to pdi (tests.completed) and DI Quality --------------------
_PDI = "pdi (DI Decision) and DI Quality"
PublishOption = Annotated[
    bool | None,
    typer.Option(
        "--publish/--no-publish",
        help=f"Send each execution's result to pdi as tests.completed. "
        f"Default: when {EVENTS_URL_VARIABLE} and {SECRET_VARIABLE} are set.",
        rich_help_panel=_PDI,
    ),
]
UploadOption = Annotated[
    bool | None,
    typer.Option(
        "--upload/--no-upload",
        help=f"Upload each execution with its report to DI Quality. "
        f"Default: when {URL_VARIABLE} is set (with {TOKEN_VARIABLE}, or in your "
        "name after qa login).",
        rich_help_panel=_PDI,
    ),
]
RepoOption = Annotated[
    str | None,
    typer.Option(
        help="Tested repository as owner/name. Default: from qa.yaml's repository.",
        metavar="OWNER/NAME",
        rich_help_panel=_PDI,
    ),
]
CommitOption = Annotated[
    str | None,
    typer.Option(
        help="Tested commit. Default: the repository's commit recorded in the fingerprint.",
        metavar="SHA",
        rich_help_panel=_PDI,
    ),
]
AppVersionOption = Annotated[
    str | None,
    typer.Option(
        "--app-version", help="Version of the application under test.", rich_help_panel=_PDI
    ),
]
JunitOption = Annotated[
    Path | None,
    typer.Option(
        "--junit",
        help="Also write a JUnit XML report of the run (for CI and DI Definition) to this file.",
        dir_okay=False,
        metavar="FILE",
    ),
]
ChangeOption = Annotated[
    str | None,
    typer.Option(help="The change the run belongs to.", metavar="CHG-n", rich_help_panel=_PDI),
]
ItemOption = Annotated[
    list[str] | None,
    typer.Option(
        "--item",
        help="A task or story key the run covers; repeatable.",
        metavar="KEY",
        rich_help_panel=_PDI,
    ),
]


def _show_version(value: bool) -> None:
    if value:
        typer.echo(f"qa-platform {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_show_version, is_eager=True, help="Show the version and exit."
        ),
    ] = False,
) -> None:
    """Local-first, deterministic QA automation platform."""


@app.command()
def init(
    directory: Annotated[
        Path, typer.Argument(help="Project directory; created if missing.")
    ] = Path("."),
    project_id: Annotated[
        str | None,
        typer.Option("--id", help="Project identifier. Default: derived from the name."),
    ] = None,
    name: Annotated[
        str | None, typer.Option(help="Project display name. Default: directory name.")
    ] = None,
) -> None:
    """Initialize a QA project. Safe to re-run: existing files are never overwritten."""
    with _cli_errors():
        result = initialize_project(directory, project_id=project_id, name=name)

    for path in result.created:
        typer.echo(f"  created  {path}")
    for path in result.existing:
        typer.echo(f"  exists   {path}")

    if Path(CONFIG_FILENAME) in result.existing and (project_id or name):
        typer.echo(
            f"Warning: {CONFIG_FILENAME} already exists; --id/--name were ignored.", err=True
        )

    project = result.config.project
    verb = "Initialized" if result.created else "Already initialized"
    typer.echo(f"{verb} project '{project.id}' in {result.root}")


@repo_app.command("add")
def repo_add(
    name: Annotated[str, typer.Argument(help="Repository name (identifier).")],
    path: Annotated[str | None, typer.Option(help="Local checkout location.")] = None,
    url: Annotated[str | None, typer.Option(help="Remote http(s) location.")] = None,
    config: ConfigOption = Path(CONFIG_FILENAME),
) -> None:
    """Add a repository to qa.yaml. At least one of --path / --url is required."""
    with _cli_errors():
        add_repository(config, name, path=path, url=url)
    typer.echo(f"Added repository '{name}' to {config}")


@project_app.command("show")
def project_show(config: ConfigOption = Path(CONFIG_FILENAME)) -> None:
    """Show the project configuration: repositories, environments, scenarios, adapters.

    Secret values are never shown: headers appear as written (with ``${NAME}``
    references), variables by name only.
    """
    with _cli_errors():
        loaded = load_config(config)
        root = config.resolve().parent
        discovery = LocalFileSource.for_project(loaded.project, root).discover()
    project = loaded.project
    typer.echo(f"Project      {project.name} ({project.id})")
    typer.echo(f"Config       {_display_path(config.resolve())}")
    scenario_dir = _display_path(root / project.scenario_dir)
    typer.echo(f"Scenarios    {scenario_dir}  ({_plural(len(discovery.documents), 'file')})")
    for problem in discovery.problems:
        typer.echo(f"             {problem.path}: {problem.message}")

    typer.echo("\nRepositories")
    if not project.repositories:
        typer.echo("  (none)")
    for repo in project.repositories:
        location = ", ".join(str(x) for x in (repo.path, repo.url) if x is not None)
        typer.echo(f"  {repo.name:<12} {location}")

    typer.echo("\nEnvironments")
    if not project.environments:
        typer.echo("  (none)")
    for env in project.environments:
        default = "  (default)" if env.name == project.default_environment else ""
        protected = "  (protected: read-only)" if env.protected else ""
        typer.echo(f"  {env.name}{default}{protected}")
        typer.echo(f"    base_url   {env.base_url or '-'}")
        for name, url in env.services.items():
            typer.echo(f"    service    {name} = {url}")
        typer.echo(f"    timeout    {env.timeout_seconds:g} s")
        if env.variables:
            typer.echo(f"    variables  {', '.join(sorted(env.variables))}")
        for name, value in env.headers.items():
            typer.echo(f"    header     {name}: {value}")
        for hook in env.setup:
            typer.echo(f"    setup      {hook}")
        for hook in env.cleanup:
            typer.echo(f"    cleanup    {hook}")
        if env.allowed_hosts:
            typer.echo(f"    hosts      also {', '.join(env.allowed_hosts)}")
        for name, file in env.mocks.items():
            typer.echo(f"    mock       {name} = {file}")

    typer.echo("\nAdapters")
    for adapter in builtin_adapters().adapters:
        configured = "configured" if adapter.name in loaded.adapters else "defaults"
        capabilities = ", ".join(sorted(adapter.capabilities))
        typer.echo(f"  {adapter.name:<12} {capabilities}  ({configured})")


@env_app.command("add")
def env_add(
    name: Annotated[str, typer.Argument(help="Environment name (identifier).")],
    base_url: Annotated[str | None, typer.Option(help="Entry point for browser tests.")] = None,
    service: Annotated[
        list[str] | None,
        typer.Option(help="Service endpoint as NAME=URL; repeatable.", metavar="NAME=URL"),
    ] = None,
    timeout: Annotated[
        float | None, typer.Option(help="Default timeout in seconds.", min=0)
    ] = None,
    default: Annotated[
        bool, typer.Option("--default", help="Make it the default environment.")
    ] = False,
    protected: Annotated[
        bool,
        typer.Option("--protected", help="Read-only: tests may not change data here (production)."),
    ] = False,
    config: ConfigOption = Path(CONFIG_FILENAME),
) -> None:
    """Add an environment to qa.yaml."""
    with _cli_errors():
        add_environment(
            config,
            name,
            base_url=base_url,
            services=_parse_services(service or []),
            timeout_seconds=timeout,
            make_default=default,
            protected=protected,
        )
    suffix = " as the default environment" if default else ""
    typer.echo(f"Added environment '{name}' to {config}{suffix}")


def _parse_services(values: list[str]) -> dict[str, str]:
    services: dict[str, str] = {}
    for value in values:
        key, sep, url = value.partition("=")
        if not sep or not key or not url:
            raise typer.BadParameter(f"expected NAME=URL, got {value!r}", param_hint="--service")
        if key in services:
            raise typer.BadParameter(f"service {key!r} given twice", param_hint="--service")
        services[key] = url
    return services


@scenario_app.command("validate")
def scenario_validate(config: ConfigOption = Path(CONFIG_FILENAME)) -> None:
    """Validate all scenarios of the project. Exits with 1 if any error is found."""
    with _cli_errors():
        report = validate_project(config)

    for issue in report.issues:
        typer.echo(f"{issue.location()}: {issue.severity.value} [{issue.code}] {issue.message}")

    errors, warnings = len(report.errors), len(report.warnings)
    summary = (
        f"Validated {_plural(report.documents, 'file')}, {_plural(report.scenarios, 'scenario')}: "
        f"{_plural(errors, 'error')}, {_plural(warnings, 'warning')}"
    )
    if report.issues:
        typer.echo("")
    typer.echo(summary)
    if not report.ok:
        raise typer.Exit(EXIT_ERROR)


@scenario_app.command("compile")
def scenario_compile(config: ConfigOption = Path(CONFIG_FILENAME)) -> None:
    """Compile scenarios into Test Specifications and save them in .qa/specifications.

    Exits with 1 if a file has errors or a specification is BLOCKED.
    """
    with _cli_errors():
        report = compile_project(
            config,
            builtin_registry(),
            available_capabilities=builtin_adapters().available_capabilities,
        )
        output = specifications_dir(config)
        write_specifications(report, output)

    for document in report.documents:
        errors = [i for i in document.issues if i.severity is IssueSeverity.ERROR]
        if errors:
            typer.echo(f"{'BLOCKED':<13}{document.path}  ({_plural(len(errors), 'error')})")
            for issue in errors:
                typer.echo(f"  {issue.location()}: [{issue.code}] {issue.message}")
        for compiled in document.specifications:
            spec = compiled.specification
            typer.echo(
                f"{compiled.status.value.upper():<13}{spec.id}  "
                f"({spec.source.path}:{spec.source.line})"
            )
            for reason in compiled.reasons:
                typer.echo(f"  {reason}")
            _print_unresolved(compiled, indent="  ")

    counts = ", ".join(
        f"{report.count(status)} {status.value.replace('_', ' ')}" for status in CompilationStatus
    )
    blocked_files = sum(1 for d in report.documents if d.blocked)
    typer.echo("")
    typer.echo(
        f"Compiled {_plural(len(report.specifications), 'specification')} from "
        f"{_plural(len(report.documents), 'file')}: {counts}"
        + (f"; {_plural(blocked_files, 'file')} with errors" if blocked_files else "")
    )
    typer.echo(f"Specifications written to {output}")
    if not report.ok:
        raise typer.Exit(EXIT_ERROR)


_AUTOMATE_ANSWERS = {"y": Automate.YES, "n": Automate.NO, "l": Automate.LATER}


@scenario_app.command("draft")
def scenario_draft(
    key: Annotated[str, typer.Argument(help="The story's key, e.g. PAY-124.", metavar="KEY")],
    file: Annotated[
        Path | None,
        typer.Option(
            "--file",
            help="Read the story from DI Definition's answer saved to this file, not the server.",
            dir_okay=False,
        ),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Write the draft here. Default: <scenario_dir>/<KEY>.feature of the project.",
            dir_okay=False,
        ),
    ] = None,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes", "-y", help="Draft every criterion and write without asking (scripts)."
        ),
    ] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force", help="Draft a story DI Definition says is not ready; the file says so."
        ),
    ] = False,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            help="Draft an existing file again from scratch, after showing the difference (its "
            "own edits are lost). Without it, an existing file is synchronised with the story.",
        ),
    ] = False,
    assist: Annotated[
        bool | None,
        typer.Option(
            "--assist/--no-assist",
            help="Also ask a model for negative and edge cases: the organization's model "
            "gateway, else Claude (needs qa-platform[assist] and Anthropic credentials; the "
            "criteria are sent to Anthropic). Every case is checked and asked for. Without "
            "either flag, a new draft asks the organization's gateway when it has one, unless "
            "--yes or assist: off in qa.yaml; --no-assist never asks.",
        ),
    ] = None,
    pages: Annotated[
        Path | None,
        typer.Option(
            "--pages",
            help="With --assist: a map of the pages (addresses, labels) the cases may use.",
            exists=True,
            dir_okay=False,
        ),
    ] = None,
    config: ConfigOption = Path(CONFIG_FILENAME),
) -> None:
    """Draft scenarios from a story's acceptance criteria: one positive scenario per AC-n.

    The story comes from DI Definition (as `qa story show`) or a saved answer
    (--file). A story that is not ready is refused unless --force. Gate 1 asks,
    per criterion, whether to automate it (yes, no, later); gate 2 shows the
    scenarios with steps outside qa's dictionary, kept under a TODO comment.

    For an existing file the command synchronises it with the story instead:
    each scenario tagged @KEY:AC-n is kept, renumbered, marked for review
    (its criterion changed) or tagged @obsolete (its criterion is gone; the
    next sync deletes it), and a new criterion goes through gate 1. Each
    change is asked for; the file's own edits stay. --overwrite drafts it
    again from scratch.

    --assist adds negative and edge cases proposed by Claude: each must quote
    its criterion word for word, and each is asked for before it is drafted.
    When the organization has a model gateway in the suite, a new draft asks it
    without --assist (not with --yes); --no-assist skips it.
    """
    try:
        if file is not None:
            story = read_story_file(file, key)
            origin = f"the file {file.name}"
        else:
            story = fetch_story(check_key(key), definition_settings(os.environ))
            origin = "DI Definition" + (f" ({story.url})" if story.url else "")
    except StorySourceError as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(EXIT_ERROR) from None

    with _cli_errors():
        loaded = load_config(config)
    root = config.resolve().parent
    scenario_dir = loaded.project.scenario_dir
    target = output if output is not None else root / scenario_dir / f"{story.key}.feature"

    _print_story_line(story)
    if story.readiness == "not_ready" and not force:
        for reason in story.blocking:
            typer.echo(f"  blocking: {reason}", err=True)
        typer.echo(
            f"Error: {story.key} is not ready in DI Definition; make it ready, or draft it "
            "anyway with --force (the file says so).",
            err=True,
        )
        raise typer.Exit(EXIT_ERROR)
    if story.unnumbered:
        typer.echo(
            f"Warning: {len(story.unnumbered)} acceptance "
            f"{'criterion' if len(story.unnumbered) == 1 else 'criteria'} without AC-n ids "
            "cannot be drafted; number them in DI Definition.",
            err=True,
        )
    if not story.criteria:
        typer.echo(
            f"Error: {story.key} has no acceptance criteria with AC-n ids to draft.", err=True
        )
        raise typer.Exit(EXIT_ERROR)

    if pages is not None and assist is not True:
        typer.echo("Error: --pages goes with --assist.", err=True)
        raise typer.Exit(EXIT_ERROR)
    registry = builtin_registry()
    existing = target.is_file() and not overwrite
    mode = assist_choice(assist, loaded.project.assist, yes=yes, existing=existing)
    if existing:
        if mode == "explicit":
            typer.echo(
                f"Error: --assist drafts a new file, and {_display_path(target)} exists; draft "
                "it again with --overwrite, or add cases to it by hand.",
                err=True,
            )
            raise typer.Exit(EXIT_ERROR)
        _sync_scenarios(story, target, registry, scenario_dir=scenario_dir, yes=yes)
        return
    drafts = [draft_scenario(story, criterion, registry) for criterion in story.criteria]

    # gate 1: what to automate
    typer.echo("")
    width = max(len(d.name) for d in drafts)
    typer.echo(f"  {'Test':<{width}}  Type  Steps")
    for d in drafts:
        steps = f"{len(d.steps) - d.todo} ready" + (f", {d.todo} TODO" if d.todo else "")
        typer.echo(f"  {d.name:<{width}}  pos   {steps}")
    answers: dict[str, Automate] = {}
    for d in drafts:
        if yes:
            answers[d.criterion.id] = Automate.YES
            continue
        answers[d.criterion.id] = _ask_automate(d.criterion.id)
    chosen = [d for d in drafts if answers[d.criterion.id] is Automate.YES]
    left_out = {ac: answer for ac, answer in answers.items() if answer is not Automate.YES}
    if not chosen:
        typer.echo("Nothing to draft: no criterion is to be automated now.")
        return

    proposed = (
        _assist_cases(story, chosen, registry, mode=mode, pages=pages, yes=yes)
        if mode != "off"
        else []
    )
    scenarios = [
        scenario
        for d in chosen
        for scenario in [d, *(p for p in proposed if p.criterion.id == d.criterion.id)]
    ]
    text = render_feature(
        story, scenarios, left_out, origin=origin, forced=story.readiness == "not_ready"
    )
    check = check_draft(
        story,
        text,
        [d.criterion.id for d in chosen],
        registry,
        path=PurePosixPath(scenario_dir.as_posix()) / target.name,
        base=PurePosixPath(scenario_dir.as_posix()),
        exact=not proposed,
    )
    if not check.ok:
        for problem in check.problems:
            typer.echo(f"  {problem}", err=True)
        typer.echo("Error: the draft does not pass its own checks; nothing was written.", err=True)
        raise typer.Exit(EXIT_ERROR)

    # gate 2: only the scenarios that need a person
    attention = [d for d in scenarios if d.todo]
    if attention:
        typer.echo("")
        typer.echo(f"{_plural(len(attention), 'scenario')} with steps to write (TODO):")
        for d in attention:
            typer.echo(f"  {d.name}")
            for step in d.steps:
                typer.echo(
                    f"    {'TODO ' if not step.ready else '     '}{step.keyword} {step.text}"
                )

    previous = target.read_text(encoding="utf-8") if target.is_file() else None
    if previous == text:
        typer.echo(f"\n{_display_path(target)} is already this draft; nothing to write.")
        return
    if previous is not None:
        typer.echo(f"\n{_display_path(target)} exists; the draft differs from it:")
        diff = difflib.unified_diff(
            previous.splitlines(keepends=True),
            text.splitlines(keepends=True),
            fromfile=f"{target.name} (now)",
            tofile=f"{target.name} (draft)",
        )
        typer.echo("".join(diff), nl=False)
        if not overwrite:
            typer.echo(
                "Error: not replaced; edit the file by hand, or replace it with --overwrite "
                "(its own edits are lost).",
                err=True,
            )
            raise typer.Exit(EXIT_ERROR)
    if not yes and not typer.confirm(f"\nWrite {_display_path(target)}?", default=True):
        typer.echo("Nothing written.")
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomically(target, text)
    ready = len(scenarios) - len(attention)
    typer.echo(
        f"Wrote {_display_path(target)}: {_plural(len(scenarios), 'scenario')}, {ready} ready, "
        f"{len(attention)} with steps to write"
        + (f"; not automated: {', '.join(left_out)}" if left_out else "")
    )
    if attention:
        typer.echo("Next: rewrite the TODO steps with docs/steps.md, then `qa scenario compile`.")


def _assist_cases(
    story: Story,
    chosen: Sequence[DraftScenario],
    registry: StepRegistry,
    *,
    mode: AssistMode,
    pages: Path | None,
    yes: bool,
) -> list[DraftScenario]:
    """Negative and edge cases from a model that pass the checks and are kept.

    ``explicit`` (``--assist``): the organization's gateway, else Anthropic; an
    error stops the draft. ``auto``: only the organization's gateway; without one
    nothing is asked, and an error is one line before the positive scenarios.
    """
    auto = mode == "auto"
    criteria = [d.criterion for d in chosen]
    try:
        gateway = _assist_gateway(quiet=auto)
    except AssistError as error:
        return _assist_failed(error, auto=auto)
    if auto and gateway is None:
        return []
    keys = ", ".join(c.id for c in criteria)
    if gateway is None:
        model = model_from_env(os.environ)
        typer.echo(
            f"\nAsking {model} for negative and edge cases of {keys} "
            "(the criteria are sent to Anthropic)..."
        )
    else:
        model = model_from_env(os.environ, gateway.model)
        default = " (on with your organization's gateway; --no-assist skips it)" if auto else ""
        typer.echo(
            f"\nAsking {model} through {gateway.organization}'s model gateway for negative and "
            f"edge cases of {keys}{default} (the criteria are sent to {gateway.host})..."
        )
    try:
        pages_text = pages.read_text(encoding="utf-8") if pages is not None else None
        request = assist_request(story, criteria, registry, pages_text)
        if gateway is None:
            answer = request_proposals(request, model=model)
        else:
            answer = request_gateway_answer(request, gateway, model=model).text
        checked = check_proposals(
            story, criteria, parse_proposals(answer), registry, taken=[d.name for d in chosen]
        )
    except (AssistError, OSError, UnicodeDecodeError) as error:
        return _assist_failed(error, auto=auto)

    for rejected in checked.rejected:
        typer.echo(f"  rejected  {rejected.name}: {rejected.reason}")
    if not checked.accepted:
        typer.echo("No proposed case holds; drafting the positive scenarios only.")
        return []
    typer.echo(f"{_plural(len(checked.accepted), 'case')} proposed:")
    kept: list[DraftScenario] = []
    for case in checked.accepted:
        steps = f"{len(case.steps) - case.todo} ready" + (
            f", {case.todo} TODO" if case.todo else ""
        )
        typer.echo(f"  {case.kind:<4}  {case.name}  ({steps})")
        typer.echo(f'        from: "{case.quote}"')
        if yes or typer.confirm(f"Keep {case.name}?", default=True):
            kept.append(case)
    return kept


def _assist_failed(error: Exception, *, auto: bool) -> list[DraftScenario]:
    """``--assist`` stops the draft; the default only says what it skipped."""
    if auto:
        typer.echo(f"--assist skipped: {error}; drafting the positive scenarios only.", err=True)
        return []
    typer.echo(f"Error: --assist: {error}; nothing was written.", err=True)
    raise typer.Exit(EXIT_ERROR) from None


def _assist_gateway(*, quiet: bool = False) -> GatewayLink | None:
    """The organization's model gateway, asked of DI Quality; None: there is none.

    Without ``QA_QUALITY_URL`` there is no organization to ask. With it, DI Quality
    must answer: a 404 (no gateway) is the only answer that lets the story go to
    Anthropic, so a sign-in or a service that cannot be read stops --assist.
    ``quiet`` (the default without ``--assist``) leaves out the note that
    Anthropic is asked instead, since then nothing is asked.
    """
    try:
        settings = quality_settings_from_env(os.environ)
    except UploadError as error:
        raise AssistError(str(error)) from None
    if settings is None:
        return None
    if settings.token is None:
        session, why = _sign_in(note=False)
        person, problem = _person_settings(settings, session, why)
        if person is None:
            raise AssistError(
                f"{URL_VARIABLE} is set, so the organization's model is asked of DI Quality: "
                f"{problem}"
            )
        settings = person
    gateway = organization_model(settings, os.environ)
    if gateway is None and not quiet:
        typer.echo("The organization has no model gateway; --assist asks Anthropic directly.")
    return gateway


_DECISION_LABELS = {
    Decision.KEEP: "keep",
    Decision.RENUMBER: "renumber",
    Decision.REVIEW: "review",
    Decision.OBSOLETE: "obsolete",
    Decision.DELETE: "delete",
    Decision.ADD: "add",
}


def _sync_scenarios(
    story: Story,
    target: Path,
    registry: StepRegistry,
    *,
    scenario_dir: Path,
    yes: bool,
) -> None:
    """``qa scenario draft`` for an existing file: the D4 synchronisation."""
    previous = target.read_text(encoding="utf-8")
    plan = plan_sync(story, previous, today=date.today().isoformat())
    changes = plan.changes
    kept = [item for item in plan.items if not item.changes]
    to_review = [item for item in kept if "still to review" in item.detail]
    typer.echo(f"\n{_display_path(target)} exists; synchronising it with {story.key}.")
    if kept:
        typer.echo(f"  {_plural(len(kept), 'item')} unchanged")
    for item in to_review:
        typer.echo(f"  {item.subject}: still to review")
    if not changes:
        typer.echo(f"{_display_path(target)} is in step with {story.key}; nothing to change.")
        return

    typer.echo("")
    width = max(len(item.subject) for item in changes)
    for item in changes:
        label = _DECISION_LABELS[item.decision]
        typer.echo(f"  {label:<8}  {item.ac:<6}  {item.subject:<{width}}  {item.detail}")

    accepted: list[SyncItem] = []
    added: dict[str, tuple[Automate, DraftScenario | None]] = {}
    for item in changes:
        if item.decision is Decision.ADD and item.criterion is not None:
            answer = Automate.YES if yes else _ask_automate(item.ac)
            draft = draft_scenario(story, item.criterion, registry)
            added[item.ac] = (answer, draft if answer is Automate.YES else None)
        elif yes or typer.confirm(
            f"{_DECISION_LABELS[item.decision].capitalize()} {item.subject} ({item.ac})?",
            default=True,
        ):
            accepted.append(item)

    text = apply_sync(story, plan, accepted, added)
    if text == previous:
        typer.echo("Nothing written: no change was accepted.")
        return
    must_have = [
        item.ac
        for item in accepted
        if item.decision in (Decision.RENUMBER, Decision.REVIEW) and item.subject != "header note"
    ] + [ac for ac, (answer, _) in added.items() if answer is Automate.YES]
    check = check_draft(
        story,
        text,
        must_have,
        registry,
        path=PurePosixPath(scenario_dir.as_posix()) / target.name,
        base=PurePosixPath(scenario_dir.as_posix()),
        exact=False,
    )
    if not check.ok:
        for problem in check.problems:
            typer.echo(f"  {problem}", err=True)
        typer.echo(
            "Error: the synchronised file does not pass its checks; nothing was written.", err=True
        )
        raise typer.Exit(EXIT_ERROR)

    typer.echo("")
    diff = difflib.unified_diff(
        previous.splitlines(keepends=True),
        text.splitlines(keepends=True),
        fromfile=f"{target.name} (now)",
        tofile=f"{target.name} (synchronised)",
    )
    typer.echo("".join(diff), nl=False)
    if not yes and not typer.confirm(f"\nWrite {_display_path(target)}?", default=True):
        typer.echo("Nothing written.")
        return
    write_text_atomically(target, text)
    applied = len(accepted) + len(added)
    typer.echo(f"Wrote {_display_path(target)}: {_plural(applied, 'change')}")
    if any(item.decision is Decision.REVIEW for item in accepted):
        typer.echo(
            "Next: check the steps of the scenarios marked REVIEW against their criteria, "
            "then delete the REVIEW comments."
        )
    if any(answer is Automate.YES and d is not None and d.todo for answer, d in added.values()):
        typer.echo("Next: rewrite the TODO steps with docs/steps.md, then `qa scenario compile`.")


def _ask_automate(ac: str) -> Automate:
    while True:
        answer = typer.prompt(f"Automate {ac}? y = yes, n = no, l = later", default="y")
        if (choice := _AUTOMATE_ANSWERS.get(answer.strip().lower()[:1])) is not None:
            return choice
        typer.echo("Answer y, n or l.")


def _print_story_line(story: Story) -> None:
    kind = f"{story.type}, " if story.type else ""
    readiness = _READINESS[story.readiness] if story.readiness else "readiness unknown"
    typer.echo(f"{story.key}  {story.title}  ({kind}{readiness})")


@app.command("test")
def test_command(
    scenario: Annotated[
        Path,
        typer.Option(
            "--scenario",
            "-s",
            help="Scenario file (relative to here, the project or scenario_dir).",
        ),
    ],
    environment: Annotated[
        str | None,
        typer.Option(
            "--environment", "-e", help="Target environment. Default: default_environment."
        ),
    ] = None,
    mode: Annotated[
        ExecutionMode | None,
        typer.Option(
            help="fe, be or full. Default: derived from the steps used.", case_sensitive=False
        ),
    ] = None,
    category: Annotated[
        TestCategory, typer.Option(help="Test category.", case_sensitive=False)
    ] = TestCategory.FUNCTIONAL,
    timeout: Annotated[
        float | None,
        typer.Option(help="Limit for each execution in seconds (default 600).", min=1, max=86_400),
    ] = None,
    mock: Annotated[
        list[str] | None,
        typer.Option(
            "--mock",
            help="Answer this service from its mock file (environment mocks:); repeatable.",
            metavar="SERVICE",
        ),
    ] = None,
    allow_writes: Annotated[
        bool,
        typer.Option(
            "--allow-writes", help="Allow changing data in a protected (read-only) environment."
        ),
    ] = False,
    json_path: Annotated[
        Path | None,
        typer.Option(
            "--json",
            help="Also write a JSON summary of the run (for CI) to this file.",
            dir_okay=False,
        ),
    ] = None,
    junit_path: JunitOption = None,
    publish: PublishOption = None,
    upload: UploadOption = None,
    repo: RepoOption = None,
    commit: CommitOption = None,
    app_version: AppVersionOption = None,
    change: ChangeOption = None,
    item: ItemOption = None,
    config: ConfigOption = Path(CONFIG_FILENAME),
) -> None:
    """Compile a scenario file and execute its ready specifications.

    Exits with 0 only if every specification was executed and passed; sending
    the result to pdi or DI Quality never changes the exit code.
    """
    options = _publish_options(repo, commit, app_version, change, item)
    with _cli_errors():
        run = run_scenario(
            config,
            scenario,
            environment=environment,
            mode=mode,
            category=category,
            steps=builtin_registry(),
            adapters=builtin_adapters(),
            timeout=timeout,
            allow_writes=allow_writes,
            mocks=mock or [],
        )
    _print_test_run(run)
    if json_path is not None:
        _write_summary(run, config, json_path)
    if junit_path is not None:
        _write_junit(run, junit_path)
    _send_run(run, config, publish, upload, options)
    if not run.ok:
        raise typer.Exit(EXIT_ERROR)


@app.command("summary")
def summary_command(
    files: Annotated[
        list[Path], typer.Argument(help="JSON summaries written by qa test/rerun --json.")
    ],
    markdown: Annotated[
        bool, typer.Option("--markdown", help="Markdown, e.g. for $GITHUB_STEP_SUMMARY.")
    ] = False,
) -> None:
    """Combine the JSON summaries of several runs into one overview (for CI).

    Exits with 0 only if every run passed.
    """
    summaries = []
    for path in files:
        try:
            summaries.append(RunSummary.model_validate_json(path.read_text(encoding="utf-8")))
        except OSError as error:
            typer.echo(f"Error: cannot read {path}: {error.strerror or error}", err=True)
            raise typer.Exit(EXIT_ERROR) from None
        except ValueError as error:
            first = str(error).splitlines()[0]
            typer.echo(f"Error: {path} is not a qa test --json summary ({first})", err=True)
            raise typer.Exit(EXIT_ERROR) from None
    typer.echo(render_markdown(summaries) if markdown else render_text(summaries), nl=False)
    if not all_ok(summaries):
        raise typer.Exit(EXIT_ERROR)


@app.command("rerun")
def rerun_command(
    execution_id: Annotated[str, typer.Argument(help="Execution id, or a unique prefix of it.")],
    failed_only: Annotated[
        bool, typer.Option("--failed-only", help="Only the test cases that did not pass.")
    ] = False,
    timeout: Annotated[
        float | None,
        typer.Option(help="Limit for the execution in seconds (default 600).", min=1, max=86_400),
    ] = None,
    allow_writes: Annotated[
        bool,
        typer.Option(
            "--allow-writes", help="Allow changing data in a protected (read-only) environment."
        ),
    ] = False,
    json_path: Annotated[
        Path | None,
        typer.Option(
            "--json", help="Also write a JSON summary of the run (for CI).", dir_okay=False
        ),
    ] = None,
    junit_path: JunitOption = None,
    publish: PublishOption = None,
    upload: UploadOption = None,
    repo: RepoOption = None,
    commit: CommitOption = None,
    app_version: AppVersionOption = None,
    change: ChangeOption = None,
    item: ItemOption = None,
    config: ConfigOption = Path(CONFIG_FILENAME),
) -> None:
    """Run an earlier execution again: same environment, mode and category,
    the scenario as it is now.

    Exits with 0 only if everything that was rerun passed; sending the result
    to pdi or DI Quality never changes the exit code.
    """
    options = _publish_options(repo, commit, app_version, change, item)
    with _cli_errors():
        try:
            run = rerun_execution(
                config,
                execution_id,
                failed_only=failed_only,
                steps=builtin_registry(),
                adapters=builtin_adapters(),
                timeout=timeout,
                allow_writes=allow_writes,
            )
        except NothingToRerunError as error:
            typer.echo(f"Nothing to rerun: {error}")
            return
    for warning in run.warnings:
        typer.echo(f"Warning: {warning}")
    _print_test_run(run)
    if json_path is not None:
        _write_summary(run, config, json_path)
    if junit_path is not None:
        _write_junit(run, junit_path)
    _send_run(run, config, publish, upload, options)
    if not run.ok:
        raise typer.Exit(EXIT_ERROR)


def _publish_options(
    repo: str | None,
    commit: str | None,
    app_version: str | None,
    change: str | None,
    items: list[str] | None,
) -> PublishOptions:
    options = PublishOptions(
        repo=repo, commit=commit, version=app_version, change=change, items=tuple(items or ())
    )
    problem = option_problem(options)
    if problem is not None:
        raise typer.BadParameter(problem)
    return options


def _pdi_settings(publish: bool | None) -> PdiSettings | None:
    """Settings when the result is to be sent; None (and why, on stderr) when not."""
    if publish is False:
        return None
    try:
        settings = settings_from_env(os.environ)
    except PublishError as error:
        typer.echo(f"pdi: not sent: {error}", err=True)
        return None
    if settings is None and publish:
        typer.echo(
            f"pdi: not sent: set {EVENTS_URL_VARIABLE} and {SECRET_VARIABLE} to send results",
            err=True,
        )
    return settings


def _quality_settings(upload: bool | None) -> QualitySettings | None:
    """Settings when the run is to be uploaded; None (and why, on stderr) when not."""
    if upload is False:
        return None
    try:
        settings = quality_settings_from_env(os.environ)
    except UploadError as error:
        typer.echo(f"quality: not uploaded: {error}", err=True)
        return None
    if settings is None and upload:
        typer.echo(
            f"quality: not uploaded: set {URL_VARIABLE} to upload runs ({SIGN_IN_HINT})",
            err=True,
        )
    return settings


def _person_settings(
    quality: QualitySettings, session: Session | None, why: str | None
) -> tuple[QualitySettings | None, str | None]:
    """Upload in the name of the person signed in with qa login; ``(None, why)`` if not."""
    if session is None:
        return None, why or SIGN_IN_HINT
    if not session.names_organizations():
        return None, (
            "this sign-in is from qa before 0.2.5 and names no organizations; run qa login again"
        )
    if session.access_token is None:
        return None, "the identity service gave no access token; run qa login again"
    problem = organization_problem(session)
    if problem is not None:
        return None, problem
    try:
        return as_person(quality, session.access_token, session.organization()), None
    except UploadError as error:
        return None, str(error)


def _send_run(
    run: TestRun,
    config: Path,
    publish: bool | None,
    upload: bool | None,
    options: PublishOptions,
) -> None:
    """Send every finished execution to pdi and DI Quality; a failure is reported, never raised."""
    finished = [r for r in run.runs if r.report is not None]
    if not finished:
        return
    pdi = _pdi_settings(publish)
    quality = _quality_settings(upload)
    if pdi is None and quality is None:
        return
    try:
        project = load_config(config).project
    except ConfigError as error:
        for name, settings in (("pdi", pdi), ("quality", quality)):
            if settings is not None:
                typer.echo(f"{name}: not sent: {error}", err=True)
        return
    session, why = _sign_in()
    started_by = session.actor() if session is not None else None
    root = config.resolve().parent
    for index, spec_run in enumerate(finished):
        report = spec_run.report
        assert report is not None
        # DI Quality first: the run's page it answers with is the event's report_url.
        uploaded = None
        if quality is not None:
            target: QualitySettings | None = quality
            if quality.token is None:
                if index > 0:  # a fresh access token for each upload: a long run outlives one
                    session, why = _sign_in(note=False)
                target, problem = _person_settings(quality, session, why)
                if target is None:
                    typer.echo(f"quality: {report.execution.id} not uploaded: {problem}", err=True)
            if target is not None:
                junit = render_junit(
                    [SuiteInput(spec_run.compiled.specification, report=report)],
                    name=str(run.scenario),
                )
                uploaded = _guarded(
                    "quality",
                    report.execution.id,
                    partial(
                        _upload_one, spec_run, junit, project, root, target, options, started_by
                    ),
                )
        if pdi is not None:
            run_url = uploaded.url if uploaded is not None else None
            flaky = uploaded.flaky if uploaded is not None else ()
            _guarded(
                "pdi",
                report.execution.id,
                partial(
                    _publish_one, report, project, root, pdi, options, started_by, run_url, flaky
                ),
            )


def _publish_one(
    report: ExecutionReport,
    project: Project,
    root: Path,
    settings: PdiSettings,
    options: PublishOptions,
    started_by: dict[str, str] | None,
    run_url: str | None,
    flaky: tuple[str, ...] = (),
) -> None:
    publication = publish_report(
        report,
        project=project,
        root=root,
        settings=settings,
        options=options,
        started_by=started_by,
        run_url=run_url,
        flaky=flaky,
    )
    _print_publication(publication, prefix="pdi: ")


def _upload_one(
    spec_run: SpecificationRun,
    junit: str,
    project: Project,
    root: Path,
    settings: QualitySettings,
    options: PublishOptions,
    started_by: dict[str, str] | None,
) -> Upload:
    assert spec_run.report is not None
    upload = upload_report(
        spec_run.report,
        results_path=spec_run.results_path,
        report_path=spec_run.report_path,
        junit_xml=junit,
        project=project,
        root=root,
        settings=settings,
        options=options,
        started_by=started_by,
    )
    _print_upload(upload, prefix="quality: ")
    return upload


def _guarded[T](name: str, execution_id: str, send: Callable[[], T]) -> T | None:
    """Run one sending and give its result; a failure is a line on stderr, never an exit code."""
    verb = "uploaded" if name == "quality" else "sent"
    try:
        return send()
    except (PublishError, ContractViolation, UploadError) as error:
        typer.echo(f"{name}: {execution_id} not {verb}: {_publish_problem(error)}", err=True)
    except Exception as error:  # a bug must not change the test run's exit code either
        if os.environ.get(DEBUG_VARIABLE) == "1":
            raise
        typer.echo(
            f"{name}: {execution_id} not {verb}: internal error: "
            f"{type(error).__name__}: {error}. This is a bug in qa-platform.",
            err=True,
        )
    return None


def _sign_in(note: bool = True) -> tuple[Session | None, str | None]:
    """The person signed in with qa login, refreshed; a problem is a note, never a failed run."""
    try:
        session, why = signed_in(os.environ)
    except Exception as error:
        if os.environ.get(DEBUG_VARIABLE) == "1":
            raise
        session, why = None, f"internal error: {type(error).__name__}"
    if note and why is not None:
        typer.echo(f"note: started_by left out: {why}", err=True)
    return session, why


def _print_publication(publication: Publication, prefix: str = "") -> None:
    for note in publication.notes:
        typer.echo(f"{prefix}note: {note}", err=True)
    payload = publication.event["payload"]
    retries = f", {publication.attempts} attempts" if publication.attempts > 1 else ""
    typer.echo(
        f"{prefix}sent tests.completed for {publication.execution_id} "
        f"({payload['outcome']}, {payload['subject']['repo']}@{payload['subject']['commit'][:12]}"
        f"; HTTP {publication.status}{retries})"
    )


def _print_upload(upload: Upload, prefix: str = "") -> None:
    for note in upload.notes:
        typer.echo(f"{prefix}note: {note}", err=True)
    verb = "uploaded" if upload.status == 201 else "uploaded again (replaced)"
    retries = f", {upload.attempts} attempts" if upload.attempts > 1 else ""
    where = f": {upload.url}" if upload.url else ""
    typer.echo(f"{prefix}{verb} {upload.execution_id} (HTTP {upload.status}{retries}){where}")
    if upload.flaky:
        typer.echo(f"{prefix}known flaky (failed before too): {', '.join(upload.flaky)}")


def _publish_problem(error: Exception) -> str:
    if isinstance(error, ContractViolation):
        return f"{error}. This is a bug in qa-platform; the event was not sent."
    return str(error)


def _write_summary(run: TestRun, config: Path, path: Path) -> None:
    summary = summarize(run, config.resolve().parent)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomically(path, summary.model_dump_json(indent=2) + "\n")
    except OSError as error:
        typer.echo(f"Error: cannot write {path}: {error.strerror or error}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    typer.echo(f"summary: {_display_path(path.resolve())}")


def _write_junit(run: TestRun, path: Path) -> None:
    problems = [f"{issue.location()}: {issue.message}" for issue in run.errors]
    suites = [
        SuiteInput(r.compiled.specification, report=r.report, problem=r.problem) for r in run.runs
    ]
    xml = render_junit(suites, name=str(run.scenario), problems=problems)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomically(path, xml)
    except OSError as error:
        typer.echo(f"Error: cannot write {path}: {error.strerror or error}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    typer.echo(f"junit: {_display_path(path.resolve())}")


def _print_unresolved(compiled: CompiledSpecification, indent: str) -> None:
    """One line per source step that matches no step definition."""
    cases_per_step = Counter(source_step_key(step) for step in compiled.unresolved)
    shown: set[tuple[int | None, str]] = set()
    for step in compiled.unresolved:
        key = source_step_key(step)
        if key in shown:  # outline cases repeat the same source step
            continue
        shown.add(key)
        repeated = f" (in {cases_per_step[key]} test cases)" if cases_per_step[key] > 1 else ""
        typer.echo(
            f"{indent}line {step.line}: {step.kind.value} {step.text!r}: {step.reason}{repeated}"
        )


def _print_test_run(run: TestRun) -> None:
    for issue in run.errors:
        typer.echo(f"{issue.location()}: error [{issue.code}] {issue.message}")
    if run.errors:
        typer.echo(
            f"\n{run.scenario} has errors; nothing was executed (see `qa scenario validate`)"
        )
        return

    counts: Counter[str] = Counter()
    for spec_run in run.runs:
        spec = spec_run.compiled.specification
        typer.echo(f"{spec.id}  ({spec.source.path}:{spec.source.line})")
        if spec_run.report is None:
            counts["not executed"] += 1
            typer.echo(f"  NOT RUN  {spec_run.problem}")
            _print_unresolved(spec_run.compiled, indent=" " * 11)
            continue
        report = spec_run.report
        counts[report.execution.status.value] += 1
        for result in report.results:
            _print_result(result)
            evidence_dir = spec_run.results_path.parent if spec_run.results_path else None
            if result.status is not ExecutionStatus.PASSED and evidence_dir is not None:
                for ref in result.evidence:
                    if ref.kind == "screenshot":
                        typer.echo(
                            f"            screenshot: {_display_path(evidence_dir / ref.path)}"
                        )
        _print_execution_problems(report)
        typer.echo(
            f"  execution {report.execution.id}: {report.execution.status.value.upper()}  "
            f"-> {_display_path(spec_run.results_path) if spec_run.results_path else '-'}"
        )
        if spec_run.report_path is not None:
            typer.echo(f"  report: {_display_path(spec_run.report_path)}")

    summary = ", ".join(f"{count} {status}" for status, count in sorted(counts.items()))
    mocked = f" (mocked: {', '.join(run.mocked)})" if run.mocked else ""
    typer.echo(
        f"\nRan {_plural(len(run.runs), 'specification')} from {run.scenario} "
        f"on {run.environment}{mocked}: {summary or 'nothing to run'}"
    )


@execution_app.command("list")
def execution_list(
    limit: Annotated[int, typer.Option(help="How many executions to show.", min=1)] = 20,
    config: ConfigOption = Path(CONFIG_FILENAME),
) -> None:
    """List the most recent executions."""
    with _cli_errors():
        executions = list_executions(config, limit)
    if not executions:
        typer.echo("No executions yet; run `qa test`.")
        return
    for execution in executions:
        started = execution.started_at or execution.created_at
        duration = (
            f"{(execution.finished_at - execution.started_at).total_seconds():.1f}s"
            if execution.started_at and execution.finished_at
            else "-"
        )
        typer.echo(
            f"{execution.id}  {execution.status.value.upper():<9} "
            f"{started.astimezone():%Y-%m-%d %H:%M}  {duration:>7}  "
            f"{execution.environment:<10} {execution.specification_id}"
        )


@execution_app.command("compare")
def execution_compare(
    first: Annotated[str, typer.Argument(help="Execution id, or a unique prefix of it.")],
    second: Annotated[str, typer.Argument(help="Execution id, or a unique prefix of it.")],
    config: ConfigOption = Path(CONFIG_FILENAME),
) -> None:
    """Compare what two executions tested (their fingerprints).

    Exits with 0 if the inputs were the same, 1 if anything differs.
    """
    with _cli_errors():
        a, b = show_execution(config, first), show_execution(config, second)
        prints = [d.report.fingerprint if d.report else None for d in (a, b)]
        for details, value in zip((a, b), prints, strict=True):
            if value is None:
                raise ExecutionNotFoundError(
                    f"execution {details.execution.id} has no fingerprint "
                    "(no results.json, or recorded before fingerprints existed)"
                )
    fa, fb = prints
    assert fa is not None and fb is not None
    lines = fingerprint_differences(fa, fb)
    only_a = sorted(set(fa.test_cases) - set(fb.test_cases))
    only_b = sorted(set(fb.test_cases) - set(fa.test_cases))
    lines += [f"test case {c} only in {a.execution.id}" for c in only_a]
    lines += [f"test case {c} only in {b.execution.id}" for c in only_b]
    if not lines:
        typer.echo(f"Same inputs ({fa.value[:23]})")
        return
    typer.echo(f"{a.execution.id} and {b.execution.id} differ in:")
    for line in lines:
        typer.echo(f"  {line}")
    raise typer.Exit(EXIT_ERROR)


@execution_app.command("show")
def execution_show(
    execution_id: Annotated[str, typer.Argument(help="Execution id, or a unique prefix of it.")],
    config: ConfigOption = Path(CONFIG_FILENAME),
) -> None:
    """Show the status, results and report location of one execution."""
    with _cli_errors():
        details = show_execution(config, execution_id)
    execution = details.execution
    typer.echo(f"Execution     {execution.id}")
    typer.echo(f"Status        {execution.status.value.upper()}")
    typer.echo(f"Specification {execution.specification_id}")
    typer.echo(
        f"Plan          {execution.plan_id} ({execution.mode.value}, {execution.category.value})"
    )
    typer.echo(f"Environment   {execution.environment}")
    if execution.rerun_of:
        typer.echo(f"Rerun of      {execution.rerun_of}")
    if execution.started_at:
        typer.echo(f"Started       {execution.started_at.astimezone():%Y-%m-%d %H:%M:%S %Z}")
    if execution.started_at and execution.finished_at:
        seconds = (execution.finished_at - execution.started_at).total_seconds()
        typer.echo(f"Duration      {seconds:.1f}s")

    report = details.report
    if report is not None and report.mocked:
        typer.echo(f"Mocked        {', '.join(report.mocked)}")
    if report is not None and report.fingerprint is not None:
        typer.echo(f"Fingerprint   {report.fingerprint.value[:23]}")
        for name, revision in report.fingerprint.repositories.items():
            typer.echo(f"Repository    {name} @ {revision}")
    if report is None:
        typer.echo("\nNo results recorded (the execution may have been interrupted).")
    else:
        typer.echo("")
        for result in report.results:
            _print_result(result)
        _print_execution_problems(report)

    typer.echo("")
    for label, path in (
        ("Report", details.report_path),
        ("Results", details.results_path),
        ("Log", details.log_path),
    ):
        typer.echo(f"{label + ':':<9}{_display_path(path) if path else 'not available'}")


@execution_app.command("publish")
def execution_publish(
    execution_id: Annotated[str, typer.Argument(help="Execution id, or a unique prefix of it.")],
    repo: RepoOption = None,
    commit: CommitOption = None,
    app_version: AppVersionOption = None,
    change: ChangeOption = None,
    item: ItemOption = None,
    config: ConfigOption = Path(CONFIG_FILENAME),
) -> None:
    """Send a stored execution's result to pdi as tests.completed (again).

    Needs QA_PDI_EVENTS_URL and QA_PDI_SIGNING_SECRET. Exits with 1 if it was not sent.
    """
    options = _publish_options(repo, commit, app_version, change, item)
    with _cli_errors():
        try:
            settings = settings_from_env(os.environ)
            if settings is None:
                raise PublishError(
                    f"pdi is not configured: set {EVENTS_URL_VARIABLE} and {SECRET_VARIABLE}"
                )
            publication = publish_execution(
                config, execution_id, settings=settings, options=options
            )
        except (PublishError, ContractViolation) as error:
            typer.echo(f"Error: not sent: {_publish_problem(error)}", err=True)
            raise typer.Exit(EXIT_ERROR) from None
    _print_publication(publication)


@execution_app.command("upload")
def execution_upload(
    execution_id: Annotated[str, typer.Argument(help="Execution id, or a unique prefix of it.")],
    repo: RepoOption = None,
    commit: CommitOption = None,
    change: ChangeOption = None,
    item: ItemOption = None,
    config: ConfigOption = Path(CONFIG_FILENAME),
) -> None:
    """Upload a stored execution with its report to DI Quality (again).

    Needs QA_QUALITY_URL, and QA_QUALITY_TOKEN or a sign-in with qa login (the run
    then goes in your name). Sent again, the run replaces the stored one. A stored
    execution is sent without JUnit XML and without started_by (who is signed in now
    need not be who ran it). Exits with 1 if it was not uploaded.
    """
    options = _publish_options(repo, commit, None, change, item)
    with _cli_errors():
        try:
            settings = quality_settings_from_env(os.environ)
            if settings is None:
                raise UploadError(
                    f"DI Quality is not configured: set {URL_VARIABLE} ({SIGN_IN_HINT})"
                )
            if settings.token is None:
                session, why = _sign_in(note=False)
                settings, problem = _person_settings(settings, session, why)
                if settings is None:
                    raise UploadError(problem or SIGN_IN_HINT)
            upload = upload_execution(config, execution_id, settings=settings, options=options)
        except UploadError as error:
            typer.echo(f"Error: not uploaded: {error}", err=True)
            raise typer.Exit(EXIT_ERROR) from None
    _print_upload(upload)


def _print_execution_problems(report: ExecutionReport) -> None:
    """Execution-level failure (unless every test case already shows it) and cleanup errors."""
    failure = report.failure
    shown = {r.failure.message for r in report.results if r.failure is not None}
    if failure is not None and not (report.results and shown == {failure.message}):
        typer.echo(f"  {failure.classification.value}: {failure.message}")
    for error in report.cleanup_errors:
        typer.echo(f"  cleanup: {error}")


def _print_result(result: TestResult) -> None:
    seconds = result.duration_ms / 1000
    typer.echo(f"  {result.status.value.upper():<9} {result.name}  ({seconds:.1f}s)")
    if result.failure is not None:
        typer.echo(f"            {result.failure.classification.value}: {result.failure.message}")
    for note in result.notes:
        typer.echo(f"            note: {note}")


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


_READINESS = {"ready": "ready", "not_ready": "not ready", "needs_attention": "needs attention"}


@story_app.command("show")
def story_show_command(
    key: Annotated[str, typer.Argument(help="The story's key, e.g. PAY-124.", metavar="KEY")],
    file: Annotated[
        Path | None,
        typer.Option(
            "--file",
            help="Read the story from DI Definition's answer saved to this file, not the server.",
            dir_okay=False,
        ),
    ] = None,
) -> None:
    """Show a story with its acceptance criteria (AC-n), as scenarios are designed from it.

    From DI Definition at QA_DEFINITION_URL (QA_DEFINITION_TOKEN when it asks for
    one, QA_DEFINITION_WORKSPACE for a workspace other than the default), or from
    a saved answer with --file.
    """
    try:
        if file is not None:
            story = read_story_file(file, key)
        else:
            story = fetch_story(check_key(key), definition_settings(os.environ))
    except StorySourceError as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    _print_story(story)


def _print_story(story: Story) -> None:
    _print_story_line(story)
    if story.url:
        typer.echo(story.url)
    for reason in story.blocking:
        typer.echo(f"  blocking: {reason}")
    for criterion in story.criteria:
        typer.echo(f"\n{criterion.id}  {criterion.format}")
        if criterion.format == "gwt" and criterion.when:
            for given in criterion.given:
                typer.echo(f"  Given {given}")
            typer.echo(f"  When {criterion.when}")
            for then in criterion.then:
                typer.echo(f"  Then {then}")
        else:
            for line in criterion.text.splitlines():
                typer.echo(f"  {line}")
    if story.unnumbered:
        typer.echo(
            f"\nWarning: {len(story.unnumbered)} acceptance criteria came without AC-n ids; "
            "scenarios cannot name them:",
            err=True,
        )
        for text in story.unnumbered:
            typer.echo(f"  - {' '.join(text.split())}", err=True)
    elif not story.criteria:
        typer.echo("\nNo acceptance criteria.")


@contextmanager
def _cli_errors() -> Iterator[None]:
    """Turn expected domain errors into a message and exit code 1."""
    try:
        yield
    except (
        ConfigError,
        ConfigEditError,
        InitError,
        StorageError,
        TestRunError,
        ExecutionNotFoundError,
    ) as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    except (typer.Exit, typer.Abort, TyperException):
        raise  # normal exits and usage errors are handled by Typer
    except KeyboardInterrupt:
        # The runner has already marked a running execution as cancelled.
        typer.echo("\nInterrupted.", err=True)
        raise typer.Exit(EXIT_INTERRUPTED) from None
    except Exception as error:
        if os.environ.get(DEBUG_VARIABLE) == "1":
            raise
        typer.echo(
            f"Internal error: {type(error).__name__}: {error}\n"
            f"This is a bug in qa-platform. Run again with {DEBUG_VARIABLE}=1 for the traceback.",
            err=True,
        )
        raise typer.Exit(EXIT_ERROR) from None
