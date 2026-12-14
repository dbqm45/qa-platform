"""`qa test --junit` and `qa rerun --junit`: JUnit XML that DI Definition links to criteria."""

import xml.etree.ElementTree as ET
from pathlib import Path

from typer.testing import CliRunner

from qa_cli.main import app
from qa_reporting.traceability import named_criteria
from qa_schemas.results import ExecutionReport
from tests.integration import test_cli_json_summary as api_cli

runner = CliRunner()
project = api_cli.project

TRACED = """\
@PAY-124
Feature: PAY-124 Orders
  Background:
    Given the client sends POST "/login" with:
      \"\"\"
      {"username": "bob", "password": "${SHOP_PASSWORD}"}
      \"\"\"
    And the client uses the token from "token"

  @PAY-124:AC-1
  Scenario: PAY-124/AC-1 Health answers ok
    When the client sends GET "/health"
    Then the response field "status" is "ok"

  @PAY-124:AC-2 @neg
  Scenario: Wrong total
    When the client sends POST "/orders" with:
      \"\"\"
      {"product": "pear", "quantity": 4}
      \"\"\"
    Then the response field "total" is "7.0"

  @PAY-125:AC-3
  Scenario: Not written yet
    When the client dances
    Then the response status is 200
"""


def _cases(path: str) -> list[ET.Element]:
    return list(ET.parse(path).getroot().iter("testcase"))


def test_junit_report_of_a_traced_run(project: Path) -> None:
    (project / "scenarios" / "orders.feature").write_text(TRACED)

    result = runner.invoke(app, ["test", "-s", "orders.feature", "--junit", "build/junit.xml"])

    assert result.exit_code == 1, result.output
    assert "junit: build/junit.xml" in result.output
    health, total, draft = _cases("build/junit.xml")
    assert health.attrib["classname"] == "PAY-124 Orders"
    assert [c.tag for c in health if c.tag != "properties"] == []
    assert total.attrib["name"] == "Wrong total [PAY-124/AC-2]"
    failure = total.find("failure")
    assert failure is not None
    assert failure.attrib["message"] == "response field 'total' is 6.0, expected 7.0"
    skipped = draft.find("skipped")
    assert skipped is not None and "cannot be resolved" in skipped.attrib["message"]
    found = [
        [str(c) for c in named_criteria(case.attrib["name"], case.attrib["classname"])]
        for case in (health, total, draft)
    ]
    assert found == [["PAY-124/AC-1"], ["PAY-124/AC-2"], ["PAY-125/AC-3"]]
    # the tags are kept with the execution, for qa execution publish and qa rerun
    execution_id = next(p.attrib["value"] for p in health.iter("property")
                        if p.attrib["name"] == "execution_id")  # fmt: skip
    stored = project / ".qa" / "executions" / execution_id / "results.json"
    report = ExecutionReport.model_validate_json(stored.read_text())
    assert report.tags == ("PAY-124", "PAY-124:AC-1")


def test_junit_report_of_an_invalid_file(project: Path) -> None:
    (project / "scenarios" / "orders.feature").write_text("Feature: F\n  Scenario: Empty\n")

    result = runner.invoke(app, ["test", "-s", "orders.feature", "--junit", "junit.xml"])

    assert result.exit_code == 1
    (case,) = _cases("junit.xml")
    error = case.find("error")
    assert error is not None and (error.text or "").startswith("scenarios/orders.feature:2: ")


def test_rerun_writes_junit_too(project: Path) -> None:
    (project / "scenarios" / "orders.feature").write_text(TRACED.split("  @PAY-124:AC-2")[0])
    first = runner.invoke(app, ["test", "-s", "orders.feature"])
    execution_id = next(
        line.split()[1].rstrip(":") for line in first.output.splitlines() if "  execution " in line
    )

    result = runner.invoke(app, ["rerun", execution_id, "--junit", "rerun.xml"])

    assert result.exit_code == 0, result.output
    (case,) = _cases("rerun.xml")
    assert case.attrib["name"] == "PAY-124/AC-1 Health answers ok"


def test_unwritable_junit_is_an_error(project: Path) -> None:
    (project / "blocker").write_text("a file, not a directory")
    result = runner.invoke(app, ["test", "-s", "orders.feature", "--junit", "blocker/j.xml"])
    assert result.exit_code == 1
    assert "Error: cannot write blocker/j.xml" in result.output
