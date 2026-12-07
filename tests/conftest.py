"""Shared pytest configuration for the platform test suite."""

from pathlib import Path

import pytest

INTEGRATION_DIR = Path(__file__).parent / "integration"


@pytest.fixture(autouse=True)
def no_suite_session(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No test sees the developer's own qa login or issuer; tests that sign in set their own."""
    session = tmp_path_factory.mktemp("suite-session") / "session.json"
    monkeypatch.setenv("QA_SUITE_SESSION_FILE", str(session))
    for name in ("QA_SUITE_ISSUER", "QA_SUITE_CLIENT_ID"):
        monkeypatch.delenv(name, raising=False)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark every test under tests/integration/ so it can be selected with -m."""
    for item in items:
        if item.path.is_relative_to(INTEGRATION_DIR):
            item.add_marker(pytest.mark.integration)
