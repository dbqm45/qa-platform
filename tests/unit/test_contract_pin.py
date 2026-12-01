"""tools/sync_contract.py: contract/ is the pinned copy of dbqm45/di-contract."""

import importlib.util
import json
import shutil
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parents[2]


def _tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sync_contract", ROOT / "tools/sync_contract.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sync_contract = _tool()


def test_pin_matches_the_copy() -> None:
    pin = sync_contract.read_pin()
    contract = json.loads((ROOT / "contract/contract.json").read_text())
    assert pin == {"repo": "dbqm45/di-contract", "version": contract["version"]}


def test_check_and_sync(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "source"
    shutil.copytree(ROOT / "contract", source)
    target = tmp_path / "contract"
    shutil.copytree(ROOT / "contract", target)
    assert sync_contract.run("check", source, "source", target) == 0

    (target / "event.schema.json").write_text("{}")
    (target / "local.json").write_text("{}")
    (source / "new.json").write_text("{}")

    assert sync_contract.run("check", source, "source", target) == 1
    out = capsys.readouterr().out
    assert "missing: contract/new.json" in out
    assert "not in the contract: contract/local.json" in out
    assert "differs: contract/event.schema.json" in out

    assert sync_contract.run("sync", source, "source", target) == 0
    assert sync_contract.differences(source, target) == []


def test_source_without_contract_json(tmp_path: Path) -> None:
    assert sync_contract.run("check", tmp_path, "empty", tmp_path / "contract") == 2


@pytest.mark.parametrize(
    "pin",
    [{"repo": "x/y"}, {"repo": "x", "version": "1.0.0"}, {"repo": "x/y", "version": "1.0"}],
)
def test_bad_pin(tmp_path: Path, pin: dict[str, str]) -> None:
    path = tmp_path / "pin.json"
    path.write_text(json.dumps(pin))
    with pytest.raises(ValueError):
        sync_contract.read_pin(path)
