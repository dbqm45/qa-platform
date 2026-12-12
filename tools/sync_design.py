"""packages/qa_reporting/design/: a pinned copy of the suite's look (dbqm45/di-contract design/).

Never edited here. The HTML report (qa_reporting.html) puts the tokens, the shared dis-* classes,
the Inter font files (as data: URLs), the state icons and the DI Quality mark into report.html, so
the file stays self-contained. design/ has no version of its own, so the pin
(tools/design-pin.json) names a commit of di-contract's main (dbqm45/pdi
docs/plan-redesign-suity.md, sections 4 and 6.7).

  python3 tools/sync_design.py sync  [--source DIR]   # copy FILES from design/ of the pinned commit
  python3 tools/sync_design.py check [--source DIR]   # compare; exit 1 with the differences

--source DIR: a local design/ directory instead of fetching the commit (tests, offline work).
Updating: change "commit" in the pin, run sync, run the tests, open a PR. A file in the copy that
FILES does not name is a difference too, and sync removes it. Exit code: 0 -- consistent or
written, 1 -- differs, 2 -- bad pin or the commit could not be fetched. Standard library and git
only.
"""

from __future__ import annotations

import argparse
import filecmp
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT / "tools" / "design-pin.json"
TARGET = ROOT / "packages" / "qa_reporting" / "design"
# The report's own mark, and the icons of a pill's states.
MARKS = ("di-quality",)
ICONS = ("ok", "progress", "waiting", "problem", "neutral")
# What the report takes from design/.
FILES = (
    "tokens.css",
    "components.css",
    "fonts/inter-latin.woff2",
    "fonts/inter-latin-ext.woff2",
    "fonts/OFL.txt",
    *(f"marks/{m}.svg" for m in MARKS),
    *(f"icons/{i}.svg" for i in ICONS),
)


def read_pin(path: Path = PIN) -> dict[str, str]:
    pin = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(pin, dict) or set(pin) != {"repo", "commit"}:
        raise ValueError("the pin has exactly two keys: repo and commit")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", str(pin["repo"])):
        raise ValueError("repo is owner/name")
    if not re.fullmatch(r"[0-9a-f]{40}", str(pin["commit"])):
        raise ValueError("commit is a full 40-character sha")
    return {"repo": str(pin["repo"]), "commit": str(pin["commit"])}


def files(root: Path) -> set[str]:
    return (
        {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
        if root.is_dir()
        else set()
    )


def differences(source: Path, target: Path = TARGET) -> list[str]:
    have = files(target)
    out = [f"not pinned: design/{f}" for f in FILES if not (source / f).is_file()]
    wanted = [f for f in FILES if (source / f).is_file()]
    out += [f"missing: {f}" for f in wanted if f not in have]
    out += [
        f"differs: {f}"
        for f in wanted
        if f in have and not filecmp.cmp(source / f, target / f, shallow=False)
    ]
    out += [f"not in design/: {f}" for f in sorted(have - set(FILES))]
    return out


def run(cmd: str, source: Path, label: str, target: Path = TARGET) -> int:
    if not (source / "tokens.css").is_file():
        print(f"✗ {label}: no tokens.css there")
        return 2
    where = target.relative_to(ROOT).as_posix() if target.is_relative_to(ROOT) else str(target)
    if cmd == "sync":
        absent = [f for f in FILES if not (source / f).is_file()]
        if absent:
            print(f"✗ {label} does not have: {', '.join(absent)}")
            return 2
        shutil.rmtree(target, ignore_errors=True)
        for f in FILES:
            (target / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / f, target / f)
        print(f"✓ {where}/ written from {label}")
        return 0
    diff = differences(source, target)
    if diff:
        print(f"✗ {where}/ differs from {label} -- do not edit it here (the source is the")
        print("  pinned repo); run sync:")
        print("\n".join(f"  - {d}" for d in diff))
        return 1
    print(f"✓ {where}/ matches {label}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("cmd", choices=["sync", "check"])
    ap.add_argument(
        "--source", type=Path, help="a design/ directory instead of fetching the commit"
    )
    ap.add_argument(
        "--target", type=Path, default=TARGET, help=argparse.SUPPRESS
    )  # tests write to a copy
    a = ap.parse_args(argv)
    try:
        pin = read_pin()
    except (OSError, ValueError) as e:
        print(f"✗ tools/design-pin.json: {e}")
        return 2
    if a.source:
        return run(a.cmd, a.source.resolve(), str(a.source), a.target.resolve())
    label = f"commit {pin['commit'][:12]} of {pin['repo']}"
    with tempfile.TemporaryDirectory() as tmp:
        url = f"https://github.com/{pin['repo']}.git"
        steps = (
            ["git", "init", "-q", tmp],
            ["git", "-C", tmp, "fetch", "-q", "--depth", "1", url, pin["commit"]],
            ["git", "-C", tmp, "checkout", "-q", "FETCH_HEAD"],
        )
        for step in steps:
            # fixed git commands; the values are checked by read_pin
            r = subprocess.run(step, capture_output=True, text=True, check=False)
            if r.returncode != 0:
                reason = (
                    r.stderr.strip().splitlines()[-1] if r.stderr.strip() else str(r.returncode)
                )
                print(f"✗ could not fetch {label}: {reason}")
                return 2
        return run(a.cmd, Path(tmp) / "design", label, a.target.resolve())


if __name__ == "__main__":
    sys.exit(main())
