"""Versions and releases of DI Quality: Conventional Commits 1.0.0 and SemVer 2.0.0.

The same rules as the suite's other products (ported from dbqm45/di-channels
scripts/lib/conventional.ts; RELEASING.md): the commits since the last tag vX.Y.Z decide the
next version, and the PR title, which becomes the commit on main (squash merge), is checked in CI.

  python3 tools/release.py prepare [major|minor|patch|X.Y.Z] [--dry-run] [--ci]
      Sets the next version in pyproject.toml and uv.lock and adds a CHANGELOG.md entry. It does
      not commit, tag or push: on main the Release workflow runs it with --ci after every merge
      (nothing to release is then not an error). 1.0.0 is always given explicitly.
  python3 tools/release.py notes X.Y.Z
      Prints the CHANGELOG.md entry of a version (the GitHub Release body).
  python3 tools/release.py lint "<PR title>"
  python3 tools/release.py lint --file .git/COMMIT_EDITMSG
      Exit code 1 if the title or message is not a Conventional Commit.

Exit codes: 0 done (or nothing to release with --ci), 1 refused, 2 usage.
Standard library and git only.
"""

from __future__ import annotations

import argparse
import datetime
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parents[1]

TYPES = (
    "feat",
    "fix",
    "perf",
    "refactor",
    "test",
    "docs",
    "style",
    "build",
    "ci",
    "chore",
    "revert",
)
MAX_SUBJECT = 72

HEADER = re.compile(r"^(?P<type>[a-z]+)(?:\((?P<scope>[^()]*)\))?(?P<bang>!)?: (?P<subject>.*)$")
SCOPE = re.compile(r"^[a-z0-9][a-z0-9._/-]*$")
BREAKING_FOOTER = re.compile(r"^BREAKING[ -]CHANGE: \S", re.MULTILINE)
# Messages git or GitHub write on their own; they never reach main as-is (squash merge),
# so they are not linted.
GENERATED = re.compile(r'^(Merge |Revert "|(fixup|squash|amend)! )')
VERSION = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
# The [project] version in pyproject.toml and the editable project in uv.lock.
PYPROJECT_VERSION = re.compile(r'^(version = ")([^"]*)(")$', re.MULTILINE)
LOCK_VERSION = re.compile(r'(\[\[package\]\]\nname = "qa-platform"\nversion = ")([^"]*)(")')

Bump = Literal["major", "minor", "patch"]


@dataclass(frozen=True)
class Header:
    type: str
    scope: str | None
    breaking: bool
    subject: str


def _first_line(message: str) -> str:
    return message.split("\n", 1)[0]


def _clean(message: str) -> str:
    lines = [line for line in message.replace("\r\n", "\n").split("\n") if not line.startswith("#")]
    return "\n".join(lines).lstrip("\n").rstrip()


def parse_header(header: str) -> Header | None:
    match = HEADER.match(header.strip())
    if not match:
        return None
    return Header(match["type"], match["scope"], bool(match["bang"]), match["subject"])


def is_breaking(message: str) -> bool:
    header = parse_header(_first_line(message))
    return bool(header and header.breaking) or bool(BREAKING_FOOTER.search(message))


def lint_message(raw: str) -> list[str]:
    """Problems with a commit message or PR title; none means it is a Conventional Commit."""
    message = _clean(raw)
    if not message:
        return ["the message is empty"]
    header = _first_line(message)
    if GENERATED.match(header):
        return []
    parsed = parse_header(header)
    if parsed is None:
        return [f'"{header}" is not "<type>(<scope>)!: <description>", e.g. "fix(cli): reject it"']
    problems: list[str] = []
    if parsed.type not in TYPES:
        problems.append(f'unknown type "{parsed.type}" - use one of: {", ".join(TYPES)}')
    if parsed.scope is not None and not SCOPE.match(parsed.scope):
        problems.append(f'scope "{parsed.scope}" should be one lowercase word, e.g. cli, deps')
    # GitHub appends the PR number on squash merge.
    subject = re.sub(r" \(#\d+\)$", "", parsed.subject)
    if not subject.strip():
        problems.append('the description after ": " is empty')
    if len(subject) > MAX_SUBJECT:
        problems.append(f"the description has {len(subject)} characters (max {MAX_SUBJECT})")
    if subject.endswith("."):
        problems.append("the description should not end with a period")
    lines = message.split("\n")
    if len(lines) > 1 and lines[1].strip():
        problems.append("leave an empty line between the header and the body")
    lowercase_footer = re.search(r"^breaking[ -]change:", message, re.IGNORECASE | re.MULTILINE)
    if lowercase_footer and not BREAKING_FOOTER.search(message):
        problems.append('write the footer as "BREAKING CHANGE: <what and how to migrate>"')
    return problems


def bump_kind(messages: Sequence[str]) -> Bump | None:
    """The bump the commits call for: breaking -> major, feat -> minor, fix/perf -> patch."""
    kind: Bump | None = None
    for message in messages:
        if is_breaking(message):
            return "major"
        header = parse_header(_first_line(message))
        if header and header.type == "feat":
            kind = "minor"
        elif header and header.type in ("fix", "perf") and kind is None:
            kind = "patch"
    return kind


def is_version(value: str) -> bool:
    return bool(VERSION.match(value))


def _parts(version: str) -> tuple[int, int, int]:
    match = VERSION.match(version)
    if not match:
        raise ValueError(f'"{version}" is not a release version X.Y.Z')
    return int(match[1]), int(match[2]), int(match[3])


def bump(current: str, kind: Bump) -> str:
    major, minor, patch = _parts(current)
    if kind == "major":
        return f"{major + 1}.0.0"
    if kind == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def next_version(current: str, kind: Bump) -> str:
    """In 0.y.z (SemVer rule 4) a breaking change bumps the minor, anything else the patch.

    1.0.0 is never computed; it is released on purpose.
    """
    if current.startswith("0."):
        return bump(current, "minor" if kind == "major" else "patch")
    return bump(current, kind)


def version_key(version: str) -> tuple[int, int, int]:
    return _parts(version)


def changelog_entry(version: str, date: str, messages: Sequence[str]) -> str:
    """A changelog entry built from the commits since the last tag."""
    commits = [(message, parse_header(_first_line(message))) for message in messages]
    sections: list[tuple[str, Callable[[str, Header], bool]]] = [
        ("Breaking", lambda message, _header: is_breaking(message)),
        ("Added", lambda _message, header: header.type == "feat"),
        ("Fixed", lambda _message, header: header.type in ("fix", "perf")),
    ]
    out = [f"## [{version}] - {date}", ""]
    used: set[int] = set()
    for title, matches in sections:
        items = [
            (index, header)
            for index, (message, header) in enumerate(commits)
            if header is not None and index not in used and matches(message, header)
        ]
        if not items:
            continue
        out += [f"### {title}", ""]
        for index, header in items:
            used.add(index)
            scope = f"**{header.scope}:** " if header.scope else ""
            out.append(f"- {scope}{header.subject}")
        out.append("")
    if not used:
        out += ["No user-visible changes (documentation, tests, CI).", ""]
    return "\n".join(out)


def insert_entry(changelog: str, entry: str) -> str:
    """Puts an entry above the first `## ` heading."""
    match = re.search(r"^## ", changelog, re.MULTILINE)
    if match is None:
        return f"{changelog.rstrip()}\n\n{entry}"
    return f"{changelog[: match.start()]}{entry}\n{changelog[match.start() :]}"


def release_notes(changelog: str, version: str) -> str | None:
    """The body of the changelog entry for `version`, or None."""
    lines = changelog.replace("\r\n", "\n").split("\n")
    start = next((i for i, line in enumerate(lines) if line.startswith(f"## [{version}]")), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    body = [line for line in lines[start + 1 : end] if not re.match(r"^\[[^\]]+\]:\s", line)]
    return "\n".join(body).strip() or None


def read_version(pyproject: str) -> str:
    match = PYPROJECT_VERSION.search(pyproject)
    if match is None:
        raise ValueError('pyproject.toml has no line version = "X.Y.Z"')
    return match[2]


def set_version(pyproject: str, lock: str, version: str) -> tuple[str, str]:
    """pyproject.toml and uv.lock with the project's version set; each has exactly one place."""
    if len(PYPROJECT_VERSION.findall(pyproject)) != 1:
        raise ValueError('pyproject.toml must have exactly one line version = "X.Y.Z"')
    if len(LOCK_VERSION.findall(lock)) != 1:
        raise ValueError("uv.lock has no single qa-platform package entry")
    return (
        PYPROJECT_VERSION.sub(lambda m: f"{m[1]}{version}{m[3]}", pyproject),
        LOCK_VERSION.sub(lambda m: f"{m[1]}{version}{m[3]}", lock),
    )


class Refused(Exception):
    pass


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def prepare(
    root: Path, wanted: str | None, *, dry_run: bool, ci: bool, today: str | None = None
) -> str:
    """Sets the next version and the changelog entry; returns what happened, raises Refused."""
    if not dry_run and _git(root, "status", "--porcelain"):
        raise Refused("the working tree has uncommitted changes - commit or stash them first")
    pyproject_path, lock_path, changelog_path = (
        root / "pyproject.toml",
        root / "uv.lock",
        root / "CHANGELOG.md",
    )
    current = read_version(pyproject_path.read_text(encoding="utf-8"))
    tags = sorted(
        (tag[1:] for tag in _git(root, "tag", "--list", "v*").split("\n") if is_version(tag[1:])),
        key=version_key,
    )
    if not tags:
        raise Refused(f"no tag vX.Y.Z yet - the Release workflow creates the first (v{current})")
    last = tags[-1]
    if last != current:
        raise Refused(
            f"pyproject.toml has {current}, the last tag is v{last} - release v{current} first"
        )
    log = _git(root, "log", "--format=%B%x00", f"v{last}..HEAD")
    messages = [message.strip() for message in log.split("\0") if message.strip()]
    kind = bump_kind(messages)
    if wanted is None:
        if kind is None:
            text = f"no feat/fix/perf or breaking change since v{last} - nothing to release"
            if ci:
                return text
            raise Refused(f"{text} (pass a version to force one)")
        version = next_version(current, kind)
    elif wanted in ("major", "minor", "patch"):
        version = bump(current, wanted)  # type: ignore[arg-type]
    elif is_version(wanted):
        version = wanted
    else:
        raise Refused(f'"{wanted}" is neither major/minor/patch nor X.Y.Z')
    if version_key(version) <= version_key(current):
        raise Refused(f"{version} is not newer than {current}")
    entry = changelog_entry(version, today or datetime.date.today().isoformat(), messages)
    because = f" call for a {kind} change" if kind else ""
    summary = f"{len(messages)} commit(s) since v{last}{because} -> {version}"
    if dry_run:
        return f"{summary}\n\n{entry}"
    pyproject, lock = set_version(
        pyproject_path.read_text(encoding="utf-8"), lock_path.read_text(encoding="utf-8"), version
    )
    pyproject_path.write_text(pyproject, encoding="utf-8")
    lock_path.write_text(lock, encoding="utf-8")
    changelog_path.write_text(
        insert_entry(changelog_path.read_text(encoding="utf-8"), entry), encoding="utf-8"
    )
    if ci:
        return f"{summary}\nVersion {version} is set"
    return (
        f"{summary}\nVersion {version} is set. Review CHANGELOG.md, then commit"
        f' "chore(release): {version}" on a branch and open a PR.'
    )


def main(argv: Sequence[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(prog="release.py", description=__doc__.split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    p_prepare = commands.add_parser("prepare", help="set the next version and the changelog entry")
    p_prepare.add_argument("version", nargs="?", help="major | minor | patch | X.Y.Z")
    p_prepare.add_argument("--dry-run", action="store_true", help="only print what would happen")
    p_prepare.add_argument("--ci", action="store_true", help="nothing to release is not an error")
    p_notes = commands.add_parser("notes", help="print the CHANGELOG.md entry of a version")
    p_notes.add_argument("version")
    p_lint = commands.add_parser("lint", help="check a PR title or commit message")
    p_lint.add_argument("message", nargs="*")
    p_lint.add_argument("--file", type=Path, help="read the message from a file (commit-msg hook)")
    args = parser.parse_args(argv)

    if args.command == "lint":
        message = args.file.read_text(encoding="utf-8") if args.file else " ".join(args.message)
        problems = lint_message(message)
        if problems:
            lines = [f"  - {problem}" for problem in problems]
            print("Not a Conventional Commit:", *lines, sep="\n", file=sys.stderr)
            types = ", ".join(TYPES)
            print(f"\n  Format: <type>(<scope>)!: <description>   types: {types}", file=sys.stderr)
            return 1
        print("Conventional Commit")
        return 0
    if args.command == "notes":
        if not is_version(args.version):
            print(f'"{args.version}" is not X.Y.Z', file=sys.stderr)
            return 1
        notes = release_notes((root / "CHANGELOG.md").read_text(encoding="utf-8"), args.version)
        if notes is None:
            print(f'CHANGELOG.md has no entry "## [{args.version}]"', file=sys.stderr)
            return 1
        print(notes)
        return 0
    try:
        print(prepare(root, args.version, dry_run=args.dry_run, ci=args.ci))
    except (Refused, ValueError) as refused:
        print(f"Refused: {refused}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
