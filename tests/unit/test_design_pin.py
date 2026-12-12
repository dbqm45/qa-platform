"""tools/sync_design.py: packages/qa_reporting/design/ is the pinned copy of di-contract design/."""

import importlib.util
import json
import shutil
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parents[2]


def _tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sync_design", ROOT / "tools/sync_design.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sync_design = _tool()


def test_the_copy_has_exactly_the_pinned_files() -> None:
    copy = sync_design.files(sync_design.TARGET)
    assert copy == set(sync_design.FILES)
    assert sync_design.read_pin()["repo"] == "dbqm45/di-contract"


def test_check_and_sync(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "design"
    shutil.copytree(sync_design.TARGET, source)
    target = tmp_path / "copy"
    shutil.copytree(sync_design.TARGET, target)
    assert sync_design.run("check", source, "source", target) == 0

    (target / "tokens.css").write_text(":root{}")
    (target / "local.css").write_text("")
    (source / "icons" / "ok.svg").unlink()

    assert sync_design.run("check", source, "source", target) == 1
    out = capsys.readouterr().out
    assert "differs: tokens.css" in out
    assert "not in design/: local.css" in out
    assert "not pinned: design/icons/ok.svg" in out
    assert sync_design.run("sync", source, "source", target) == 2  # the source lacks a file

    shutil.copyfile(sync_design.TARGET / "icons" / "ok.svg", source / "icons" / "ok.svg")
    assert sync_design.run("sync", source, "source", target) == 0
    assert sync_design.differences(source, target) == []


def test_source_without_tokens(tmp_path: Path) -> None:
    assert sync_design.run("check", tmp_path, "empty", tmp_path / "copy") == 2


@pytest.mark.parametrize(
    "pin",
    [{"repo": "x/y"}, {"repo": "x", "commit": "a" * 40}, {"repo": "x/y", "commit": "abc123"}],
)
def test_bad_pin(tmp_path: Path, pin: dict[str, str]) -> None:
    path = tmp_path / "pin.json"
    path.write_text(json.dumps(pin))
    with pytest.raises(ValueError):
        sync_design.read_pin(path)
