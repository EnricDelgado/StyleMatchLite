"""Shared fixtures for the StyleMatch Lite test suite.

Levels (see tests/TEST_PLAN.md): unit, integration, ui run by default; blender and live are skipped unless asked
for with --blender / --live (and skipped anyway when Blender or the credentials are missing).

Safety nets that apply to EVERY test that is not marked `live`:
  * no network: sockets may only connect to localhost (a test that forgets a fake fails loudly);
  * no real Claude: the API client and the `claude` CLI are replaced by stubs that raise;
  * no writes into the repo: favourites, judgments, caches and work/ point into a temporary directory;
  * no keys from the developer's shell: the source / Claude credentials are removed from the environment.
"""

from __future__ import annotations

import shutil
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qa_support import (BLENDER, CREDENTIAL_VARS, QA_PORT, Api, FakeClaude, FakeHTTP,  # noqa: E402
                        _NoSleep, default_routes, load, make_candidate)
LEVELS = ("unit", "integration", "ui", "blender")


# ---------------------------------------------------------------- options, markers, levels by folder

def pytest_addoption(parser):
    parser.addoption("--blender", action="store_true", help="run the tests marked 'blender' (needs Blender)")
    parser.addoption("--live", action="store_true",
                     help="run the tests marked 'live' (real Claude / source APIs; spends credits)")


@pytest.hookimpl(tryfirst=True)   # before -m deselects: the folder markers must already be there
def pytest_collection_modifyitems(config, items):
    """Each test gets the marker of the folder it lives in (tests/unit -> unit, ...); blender/live are skipped
    unless their option is given and what they need is there."""
    have_blender = Path(BLENDER).exists()
    for item in items:
        parts = Path(str(item.fspath)).parts
        for level in LEVELS:
            # get_closest_marker, not `in item.keywords`: the folder's own name is already a keyword (pytest 8
            # directory nodes), which -k sees but -m doesn't.
            if level in parts and item.get_closest_marker(level) is None:
                item.add_marker(getattr(pytest.mark, level))
        if item.get_closest_marker("blender"):
            if not config.getoption("--blender"):
                item.add_marker(pytest.mark.skip(reason="Blender test: run with --blender"))
            elif not have_blender:
                item.add_marker(pytest.mark.skip(reason=f"Blender not found at {BLENDER} (set BLENDER_BIN)"))
        if item.get_closest_marker("live") and not config.getoption("--live"):
            item.add_marker(pytest.mark.skip(reason="live test (real APIs, spends credits): run with --live"))


# ---------------------------------------------------------------- isolation (autouse)

_real_connect = socket.socket.connect
_LOCAL = {"127.0.0.1", "::1", "localhost"}


@pytest.fixture(autouse=True)
def no_network(request, monkeypatch):
    """Only loopback connections (the app's own server in the integration/UI tests)."""
    if request.node.get_closest_marker("live"):
        return

    def guarded(sock, address):
        host = address[0] if isinstance(address, tuple) else address
        if sock.family == socket.AF_UNIX or host in _LOCAL:
            return _real_connect(sock, address)
        raise RuntimeError(f"Network call to {address!r} blocked in tests: use the fake_http / fake_claude fixtures")
    monkeypatch.setattr(socket.socket, "connect", guarded)


@pytest.fixture(autouse=True)
def clean_env(request, monkeypatch):
    if request.node.get_closest_marker("live"):
        return
    for var in CREDENTIAL_VARS:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def app_dirs(request, tmp_path, monkeypatch):
    """Point every file the app writes into tmp_path. Only patches modules the test already imported, so a test
    of one module doesn't depend on the others importing cleanly."""
    root = tmp_path / "app"
    root.mkdir()
    mods = sys.modules
    if "favourites" in mods:
        monkeypatch.setattr(mods["favourites"], "PATH", root / "favourites.json")
    if "sources" in mods:
        monkeypatch.setattr(mods["sources"], "CACHE_DIR", root / ".cache")
        monkeypatch.setattr(mods["sources"], "_ph_assets", None, raising=False)
        monkeypatch.setattr(mods["sources"], "_ph_loaded_at", 0.0, raising=False)
    if "pipeline" in mods:
        p = mods["pipeline"]
        monkeypatch.setattr(p, "JUDGMENTS", root / "judgments", raising=False)
        monkeypatch.setattr(p, "POOLS", {}, raising=False)
    if "assets" in mods:
        monkeypatch.setattr(mods["assets"], "WORK", root / "work")
        (root / "work").mkdir()
    if "animate" in mods:
        a = mods["animate"]
        for name, file in (("BLENDER_RIG_CACHE", "blender_rigs.json"), ("RIG_CACHE", "rigged.json")):
            if hasattr(a, name):
                monkeypatch.setattr(a, name, root / "work" / file)
    if "server" in mods:
        mods["server"].JOBS.clear()
    return root


@pytest.fixture(autouse=True)
def no_real_claude(request, monkeypatch):
    """The Anthropic client and the `claude` CLI raise unless the test is `live`. fake_claude replaces
    claude_json itself; tests of the parsers patch these two again with their own stubs."""
    if request.node.get_closest_marker("live") or "pipeline" not in sys.modules:
        return
    p = sys.modules["pipeline"]

    def blocked(*_a, **_k):
        raise RuntimeError("Real Claude call blocked in tests: use the fake_claude fixture")
    monkeypatch.setattr(p, "client", blocked)
    monkeypatch.setattr(p, "_claude_bin", blocked)


# ---------------------------------------------------------------- recorded data and fakes

@pytest.fixture
def recorded():
    return load


@pytest.fixture
def fake_http(monkeypatch):
    import sources
    http = default_routes(FakeHTTP())
    monkeypatch.setattr(sources, "get_json", http.get_json)
    if "pipeline" in sys.modules:
        monkeypatch.setattr(sys.modules["pipeline"], "_fetch", http.fetch)
    return http


@pytest.fixture
def fake_claude(monkeypatch):
    import pipeline
    fake = FakeClaude()
    monkeypatch.setattr(pipeline, "claude_json", fake)
    return fake


# ---------------------------------------------------------------- misc helpers

@pytest.fixture
def blender_bin():
    if not Path(BLENDER).exists() or not shutil.which(BLENDER):
        pytest.skip("Blender not found")
    return BLENDER


@pytest.fixture
def candidate():
    return make_candidate


# ---------------------------------------------------------------- the app's HTTP server (integration / UI)

@pytest.fixture
def http_server(app_dirs, monkeypatch):
    """server.Handler on 127.0.0.1:QA_PORT in a thread of this process, so the test can swap in fakes and data
    folders (and coverage sees the server code). Not in demo mode unless the test sets demo.ON."""
    import threading
    from http.server import ThreadingHTTPServer
    import assets
    import demo
    import favourites
    import pipeline
    import server
    import sources
    monkeypatch.setattr(favourites, "PATH", app_dirs / "favourites.json")
    monkeypatch.setattr(sources, "CACHE_DIR", app_dirs / ".cache")
    monkeypatch.setattr(pipeline, "JUDGMENTS", app_dirs / "judgments")
    monkeypatch.setattr(pipeline, "POOLS", {})
    monkeypatch.setattr(assets, "WORK", app_dirs / "work")
    (app_dirs / "work").mkdir(exist_ok=True)
    monkeypatch.setattr(demo, "ON", False)
    server.JOBS.clear()
    httpd = ThreadingHTTPServer(("127.0.0.1", QA_PORT), server.Handler)
    httpd.daemon_threads = True
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    t.start()
    yield Api(f"http://127.0.0.1:{QA_PORT}")
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def demo_on(monkeypatch):
    """Demo mode in the in-process server. The recorded search's cosmetic pauses (1.6 s) are skipped."""
    import demo
    monkeypatch.setattr(demo, "ON", True)
    import time as _time
    monkeypatch.setattr(demo, "time", _NoSleep(_time))
    return demo


