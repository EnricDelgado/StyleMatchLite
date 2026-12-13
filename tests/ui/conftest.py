"""UI test fixtures: the real app (`python server.py --demo`) on 127.0.0.1:8780 with a temporary data folder, and
Chromium pages (pytest-playwright) that never leave the machine: requests to other hosts are answered with a
placeholder image (thumbnails) or blocked (everything else), and recorded. Screenshots go to the evidence folder."""

from __future__ import annotations

import datetime
import re
from pathlib import Path

import pytest

from qa_support import BLENDER, ROOT, png_bytes, start_app_process, stop_app_process

SHOTS = ROOT / "entregas" / "actividad2" / "evidencias" / "capturas_ui"


def blender_stand_in(folder: Path) -> Path:
    """An executable that is not Blender. The page only asks the server *whether* Blender exists (/api/config) to
    offer Animate; tests that open the dialog without starting a job never run it. Used where Blender isn't
    installed (CI), so the page tests check the same thing on every machine. Jobs that need the real Blender are
    marked `blender` and skipped there."""
    exe = folder / "blender-stand-in"
    exe.write_text("#!/bin/sh\necho 'not Blender: a stand-in for the UI tests' >&2\nexit 1\n")
    exe.chmod(0o755)
    return exe


@pytest.fixture(scope="module")
def demo_app(tmp_path_factory):
    """One demo server per test module (its favourites persist across that module's tests, like a session)."""
    data = tmp_path_factory.mktemp("demo-data")
    env = {} if Path(BLENDER).exists() else {"BLENDER_BIN": str(blender_stand_in(data))}
    proc, base = start_app_process(data, "--demo", env=env)
    yield {"base": base, "data": data}
    stop_app_process(proc)


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    return {**browser_context_args, "viewport": {"width": 1440, "height": 900}, "accept_downloads": True,
            "color_scheme": "light"}


class Page:
    """A Playwright page plus what the test needs to check it stayed local and clean."""

    def __init__(self, page, base):
        self.p, self.base = page, base
        self.external: list[str] = []
        self.console_errors: list[str] = []
        self.page_errors: list[str] = []


@pytest.fixture
def ui(page, demo_app, request):
    """The app's page, loaded and configured (waits for /api/config to be applied)."""
    w = Page(page, demo_app["base"])
    placeholder = png_bytes((180, 180, 180), (64, 64))
    allow = set(getattr(request.node.get_closest_marker("allow_hosts"), "args", ()) or ())

    def route(r):
        url = r.request.url
        if url.startswith(w.base):
            return r.continue_()
        host = re.sub(r"^https?://([^/]+).*$", r"\1", url)
        if host in allow:
            return r.continue_()
        w.external.append(url)
        if r.request.resource_type == "image":
            return r.fulfill(status=200, content_type="image/png", body=placeholder)
        return r.abort()
    page.route("**/*", route)
    page.on("console", lambda m: m.type == "error" and w.console_errors.append(m.text))
    page.on("pageerror", lambda e: w.page_errors.append(str(e)))
    with page.expect_response(lambda r: r.url.endswith("/api/config")):
        page.goto(w.base + "/")
    page.wait_for_function("() => document.getElementById('go').textContent === 'Show demo results'")
    return w


@pytest.fixture
def shot(request):
    """shot(page, "name") saves evidence/capturas_ui/<date>_<test>_<name>.png and returns the path."""
    SHOTS.mkdir(parents=True, exist_ok=True)
    day = datetime.date.today().isoformat()
    name = request.node.name.lower().replace("[chromium-", "[").replace("[chromium]", "").removeprefix("test_")
    test = re.sub(r"[^a-z0-9]+", "-", name).strip("-")[:70]

    def take(page, name: str, **kw) -> Path:
        path = SHOTS / f"{day}_{test}_{name}.png"
        page.screenshot(path=str(path), **kw)
        return path
    return take
