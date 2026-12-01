"""The contract/ directory: a pinned copy of the suite contract, never edited here.

The source is dbqm45/di-contract (``tools/contract-pin.json``), as in pdi. DI Quality reads
contract/ at run time: every ``tests.completed`` event is checked against
``contract/event.schema.json`` before it is sent to pdi (``qa_execution.pdi``).

  python3 tools/sync_contract.py sync  [--source DIR]   # replace contract/ with the pinned tag's
  python3 tools/sync_contract.py check [--source DIR]   # compare file by file; 1 if they differ

--source DIR: a local contract/ directory instead of cloning the tag (tests, offline work).
Updating: change "version" in the pin, run sync, run the tests, open a PR. Exit code: 0 --
consistent or written, 1 -- differs, 2 -- bad pin or the tag could not be fetched.
Standard library and git only.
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
PIN = ROOT / "tools" / "contract-pin.json"
TARGET = ROOT / "contract"


def read_pin(path: Path = PIN) -> dict[str, str]:
    pin = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(pin, dict) or set(pin) != {"repo", "version"}:
        raise ValueError("the pin has exactly two keys: repo and version")
    repo, version = str(pin["repo"]), str(pin["version"])
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("repo is owner/name and version is X.Y.Z")
    return {"repo": repo, "version": version}


def files(root: Path) -> set[str]:
    return {
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }


def differences(source: Path, target: Path = TARGET) -> list[str]:
    want = files(source)
    have = files(target) if target.is_dir() else set()
    out = [f"missing: contract/{f}" for f in sorted(want - have)]
    out += [f"not in the contract: contract/{f}" for f in sorted(have - want)]
    out += [
        f"differs: contract/{f}"
        for f in sorted(want & have)
        if not filecmp.cmp(source / f, target / f, shallow=False)
    ]
    return out


def run(cmd: str, source: Path, label: str, target: Path = TARGET) -> int:
    if not (source / "contract.json").is_file():
        print(f"✗ {label}: no contract.json there")
        return 2
    if cmd == "sync":
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(source, target)
        print(f"✓ contract/ written from {label}")
        return 0
    diff = differences(source, target)
    if diff:
        print(f"✗ contract/ differs from {label} -- do not edit it here (the source is the pinned")
        print("  repo); run sync:")
        print("\n".join(f"  - {d}" for d in diff))
        return 1
    print(f"✓ contract/ matches {label}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("cmd", choices=["sync", "check"])
    ap.add_argument("--source", type=Path, help="a contract/ directory instead of cloning the tag")
    a = ap.parse_args(argv)
    try:
        pin = read_pin()
    except (OSError, ValueError) as e:
        print(f"✗ tools/contract-pin.json: {e}")
        return 2
    if a.source:
        return run(a.cmd, a.source.resolve(), str(a.source))
    tag = f"contract-v{pin['version']}"
    label = f"tag {tag} in {pin['repo']}"
    with tempfile.TemporaryDirectory() as tmp:
        url = f"https://github.com/{pin['repo']}.git"
        r = subprocess.run(
            ["git", "clone", "-q", "--depth", "1", "--branch", tag, url, tmp],
            capture_output=True,
            text=True,
            check=False,
        )
        if r.returncode != 0:
            last = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else r.returncode
            print(f"✗ could not fetch {label}: {last}")
            return 2
        return run(a.cmd, Path(tmp) / "contract", label)


if __name__ == "__main__":
    sys.exit(main())
