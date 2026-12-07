"""Fixtures for integration tests: a local web server and a launchable browser."""

import importlib.util
import os
import threading
from collections.abc import Iterator
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

FORM_PAGE = """<title>Login</title>
<h1 id="hello">Hello</h1>
<form action="/welcome.html" method="get">
  <label>Email <input name="email"></label>
  <label>Password <input name="password" type="password"></label>
  <label>Country <select name="country">
    <option value="">choose</option>
    <option value="pl">Poland</option>
    <option value="de">Germany</option>
  </select></label>
  <label><input type="checkbox" name="remember"> Remember me</label>
  <button type="submit" data-testid="login-button">Log in</button>
</form>
<button disabled>Delete</button>
<button>Save</button> <button>Save</button>
<span data-testid="Profile">avatar</span> <a href="/profile">Profile</a>
<p style="display:none">Secret</p>
<div id="toast">Saved!</div>
<div id="late-slot"></div>
<script>
  console.error("analytics failed to load");
  setTimeout(() => document.getElementById("toast").remove(), 300);
  const late = () => { document.getElementById("late-slot").innerHTML = "<p>Loaded later</p>"; };
  setTimeout(late, 300);
</script>"""

PAGES = {
    "index.html": "<title>Home</title><h1>Home</h1><a id='next' href='/second.html'>next</a>",
    "second.html": "<title>Second</title><h1>Second</h1>",
    "form.html": FORM_PAGE,
    "welcome.html": "<title>Welcome</title><h1>Welcome</h1>",
}
DEFAULT_EXECUTABLE = Path("/opt/pw-browsers/chromium")


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture(scope="session")
def web_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("site")
    for name, html in PAGES.items():
        (root / name).write_text(f"<!doctype html><html><body>{html}</body></html>")
    return root


@pytest.fixture(scope="session")
def web_server(web_root: Path) -> Iterator[str]:
    """Base URL of a local HTTP server serving ``web_root``; missing files give 404."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_QuietHandler, directory=str(web_root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="session")
def browser_config() -> dict[str, Any]:
    """``adapters.playwright`` settings that work on this machine, or skip.

    Uses ``QA_TEST_BROWSER_EXECUTABLE`` or a pre-installed Chromium when present,
    otherwise the browser installed by ``playwright install``. With
    ``QA_TEST_REQUIRE_BROWSER=1`` (set in CI) a missing browser fails the tests
    instead of skipping them, so browser tests cannot silently stop running.
    """
    from playwright.sync_api import Error, sync_playwright

    executable = os.environ.get("QA_TEST_BROWSER_EXECUTABLE")
    if executable is None and DEFAULT_EXECUTABLE.exists():
        executable = str(DEFAULT_EXECUTABLE)
    config: dict[str, Any] = {"executable_path": executable} if executable else {}
    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(executable_path=executable).close()
        except Error as exc:
            reason = (
                f"no launchable Chromium ({str(exc).splitlines()[0]}); "
                "run `uv run playwright install chromium`"
            )
            if os.environ.get("QA_TEST_REQUIRE_BROWSER") == "1":
                pytest.fail(reason, pytrace=False)
            pytest.skip(reason)
    return config


APP_PATH = Path(__file__).parents[2] / "examples/app/shop_app.py"


def load_shop_app() -> ModuleType:
    """The example application module (``examples/`` is not a package)."""
    spec = importlib.util.spec_from_file_location("shop_app", APP_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def shop_server() -> Iterator[Any]:
    """A running Example Shop; call ``shop_server.state.reset()`` for a clean state."""
    server = load_shop_app().ShopServer(("127.0.0.1", 0))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def suite_identity() -> Iterator[Any]:
    """The suite identity service on 127.0.0.1 (http is allowed there), answering as Keycloak."""
    import httpx

    from tests.unit.test_suite_login import FakeIdentity

    fake = FakeIdentity(interval=1, polls=["ok"])

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            request = httpx.Request(
                self.command,
                f"{fake.issuer.split('/realms')[0]}{self.path}",
                content=self.rfile.read(length),
            )
            response = fake.handle(request)
            body = response.content
            self.send_response(response.status_code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _answer

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    fake.issuer = f"http://127.0.0.1:{server.server_address[1]}/realms/suite"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield fake
    server.shutdown()
    server.server_close()
