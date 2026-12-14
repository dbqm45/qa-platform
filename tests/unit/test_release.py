"""tools/release.py: versions from Conventional Commits, the changelog and the PR title check."""

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parents[2]


def _tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("release", ROOT / "tools/release.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look the module up while the class is built
    spec.loader.exec_module(module)
    return module


release = _tool()


@pytest.mark.parametrize(
    "title",
    [
        "feat(cli): draft scenarios from acceptance criteria",
        "fix: keep the report readable offline",
        "feat(contract)!: require started_by",
        "ci: release from Conventional Commits (#8)",
        "Merge pull request #1 from somewhere",
    ],
)
def test_lint_accepts(title: str) -> None:
    assert release.lint_message(title) == []


@pytest.mark.parametrize(
    ("title", "problem"),
    [
        ("TASK-128: qa summary", "is not"),
        ("feature(cli): add", "unknown type"),
        ("feat(CLI): add", "lowercase"),
        ("fix: end with a period.", "period"),
        ("feat: " + "x" * 73, "73 characters"),
        ("feat: ", "is not"),  # the header is trimmed, so nothing follows the colon
        ("", "empty"),
        ("feat: add\nno blank line", "empty line"),
        ("feat: add\n\nbreaking change: lower case", "BREAKING CHANGE"),
    ],
)
def test_lint_refuses(title: str, problem: str) -> None:
    problems = release.lint_message(title)
    assert problems and any(problem in p for p in problems), problems


def test_bump_kind_and_next_version() -> None:
    assert release.bump_kind(["docs: a", "test: b"]) is None
    assert release.bump_kind(["fix: a", "docs: b"]) == "patch"
    assert release.bump_kind(["fix: a", "feat: b"]) == "minor"
    assert release.bump_kind(["feat: a", "fix!: b"]) == "major"
    assert release.bump_kind(["chore: a\n\nBREAKING CHANGE: the CLI moved"]) == "major"
    # In 0.y.z a breaking change raises the minor and anything else the patch (SemVer rule 4).
    assert release.next_version("0.2.0", "minor") == "0.2.1"
    assert release.next_version("0.2.3", "major") == "0.3.0"
    assert release.next_version("1.2.3", "minor") == "1.3.0"
    assert release.next_version("1.2.3", "major") == "2.0.0"
    with pytest.raises(ValueError):
        release.bump("1.2", "patch")


def test_changelog_entry_insert_and_notes() -> None:
    entry = release.changelog_entry(
        "0.2.1",
        "2026-12-15",
        ["feat(cli): draft scenarios", "fix: a typo", "docs: readme", "feat!: drop v1"],
    )
    assert entry.startswith("## [0.2.1] - 2026-12-15\n")
    assert "### Breaking\n\n- drop v1\n" in entry
    assert "### Added\n\n- **cli:** draft scenarios\n" in entry
    assert "### Fixed\n\n- a typo\n" in entry
    assert "readme" not in entry
    assert "No user-visible changes" in release.changelog_entry(
        "0.2.1", "2026-12-15", ["docs: readme"]
    )

    changelog = release.insert_entry(
        "# Changelog\n\nIntro.\n\n## [0.2.0] - 2026-12-14\n\n- first\n", entry
    )
    assert changelog.index("## [0.2.1]") < changelog.index("## [0.2.0]")
    assert release.release_notes(changelog, "0.2.0") == "- first"
    notes = release.release_notes(changelog, "0.2.1")
    assert notes is not None and notes.startswith("### Breaking")
    assert release.release_notes(changelog, "9.9.9") is None


def test_set_version_touches_only_the_project() -> None:
    pyproject = (
        '[project]\nname = "qa-platform"\nversion = "0.2.0"\n\n'
        '[tool.ruff]\ntarget-version = "py312"\n'
    )
    lock = (
        '[[package]]\nname = "pytest"\nversion = "8.3.0"\n\n'
        '[[package]]\nname = "qa-platform"\nversion = "0.2.0"\nsource = { editable = "." }\n'
    )
    new_pyproject, new_lock = release.set_version(pyproject, lock, "0.2.1")
    assert 'version = "0.2.1"' in new_pyproject and 'target-version = "py312"' in new_pyproject
    assert 'name = "pytest"\nversion = "8.3.0"' in new_lock
    assert 'name = "qa-platform"\nversion = "0.2.1"' in new_lock
    with pytest.raises(ValueError):
        release.set_version(pyproject, 'name = "pytest"\n', "0.2.1")


def test_the_repository_is_ready_to_release() -> None:
    """pyproject.toml, uv.lock and CHANGELOG.md agree, so the Release workflow can tag it."""
    version = release.read_version((ROOT / "pyproject.toml").read_text())
    assert release.is_version(version)
    lock = (ROOT / "uv.lock").read_text()
    assert f'name = "qa-platform"\nversion = "{version}"' in lock
    assert release.release_notes((ROOT / "CHANGELOG.md").read_text(), version), (
        "no CHANGELOG.md entry"
    )


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository at tag v0.2.0 with the same three files as this one."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "qa-platform"\nversion = "0.2.0"\n')
    (tmp_path / "uv.lock").write_text('[[package]]\nname = "qa-platform"\nversion = "0.2.0"\n')
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## [0.2.0] - 2026-12-14\n\n- first\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "chore(release): 0.2.0")
    _git(tmp_path, "tag", "v0.2.0")
    return tmp_path


def _commit(repo: Path, message: str) -> None:
    (repo / "work.txt").write_text(message)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", message)


def test_prepare_from_the_commits(repo: Path) -> None:
    _commit(repo, "docs: explain")
    assert "nothing to release" in release.prepare(repo, None, dry_run=False, ci=True)
    with pytest.raises(release.Refused, match="nothing to release"):
        release.prepare(repo, None, dry_run=False, ci=False)

    _commit(repo, "feat(cli): draft scenarios")
    preview = release.prepare(repo, None, dry_run=True, ci=False, today="2026-12-15")
    assert "-> 0.2.1" in preview and "**cli:** draft scenarios" in preview
    assert 'version = "0.2.0"' in (repo / "pyproject.toml").read_text()  # a dry run writes nothing

    assert "Version 0.2.1 is set" in release.prepare(
        repo, None, dry_run=False, ci=True, today="2026-12-15"
    )
    assert 'version = "0.2.1"' in (repo / "pyproject.toml").read_text()
    assert 'version = "0.2.1"' in (repo / "uv.lock").read_text()
    changelog = (repo / "CHANGELOG.md").read_text()
    assert changelog.index("## [0.2.1] - 2026-12-15") < changelog.index("## [0.2.0]")

    with pytest.raises(release.Refused, match="uncommitted"):
        release.prepare(repo, None, dry_run=False, ci=True)


def test_prepare_refuses(repo: Path) -> None:
    _commit(repo, "fix: a")
    with pytest.raises(release.Refused, match="not newer"):
        release.prepare(repo, "0.1.9", dry_run=True, ci=False)
    with pytest.raises(release.Refused, match="neither"):
        release.prepare(repo, "next", dry_run=True, ci=False)
    assert "-> 1.0.0" in release.prepare(repo, "1.0.0", dry_run=True, ci=False)
    assert "-> 0.3.0" in release.prepare(repo, "minor", dry_run=True, ci=False)

    _git(repo, "tag", "-d", "v0.2.0")
    with pytest.raises(release.Refused, match="no tag"):
        release.prepare(repo, None, dry_run=True, ci=False)
    _git(repo, "tag", "v0.1.0")
    with pytest.raises(release.Refused, match=r"the last tag is v0\.1\.0"):
        release.prepare(repo, None, dry_run=True, ci=False)


def test_main_lint_and_notes(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert release.main(["lint", "feat(cli): add"], root=repo) == 0
    assert release.main(["lint", "TASK-1: add"], root=repo) == 1
    assert "Not a Conventional Commit" in capsys.readouterr().err
    message = repo / "MSG"
    message.write_text("fix: a\n\n# a comment git adds\n")
    assert release.main(["lint", "--file", str(message)], root=repo) == 0
    capsys.readouterr()
    assert release.main(["notes", "0.2.0"], root=repo) == 0
    assert capsys.readouterr().out.strip() == "- first"
    assert release.main(["notes", "0.3.0"], root=repo) == 1
    assert release.main(["notes", "v0.2"], root=repo) == 1
    assert release.main(["prepare", "next", "--dry-run"], root=repo) == 1
