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

import base64
import io
import json
import os
import re
import shutil
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(__file__).resolve().parent / "data"
sys.path.insert(0, str(ROOT))

BLENDER = os.environ.get("BLENDER_BIN", "/Applications/Blender.app/Contents/MacOS/Blender")
CREDENTIAL_VARS = ("POLYPIZZA_API_KEY", "SKETCHFAB_API_TOKEN", "ANTHROPIC_API_KEY", "STYLEMATCH_BACKEND",
                   "STYLEMATCH_DEMO")
LEVELS = ("unit", "integration", "ui", "blender")


# ---------------------------------------------------------------- options, markers, levels by folder

def pytest_addoption(parser):
    parser.addoption("--blender", action="store_true", help="run the tests marked 'blender' (needs Blender)")
    parser.addoption("--live", action="store_true",
                     help="run the tests marked 'live' (real Claude / source APIs; spends credits)")


def pytest_collection_modifyitems(config, items):
    """Each test gets the marker of the folder it lives in (tests/unit -> unit, ...); blender/live are skipped
    unless their option is given and what they need is there."""
    have_blender = Path(BLENDER).exists()
    for item in items:
        parts = Path(str(item.fspath)).parts
        for level in LEVELS:
            if level in parts and level not in item.keywords:
                item.add_marker(getattr(pytest.mark, level))
        if "blender" in item.keywords:
            if not config.getoption("--blender"):
                item.add_marker(pytest.mark.skip(reason="Blender test: run with --blender"))
            elif not have_blender:
                item.add_marker(pytest.mark.skip(reason=f"Blender not found at {BLENDER} (set BLENDER_BIN)"))
        if "live" in item.keywords and not config.getoption("--live"):
            item.add_marker(pytest.mark.skip(reason="live test (real APIs, spends credits): run with --live"))


# ---------------------------------------------------------------- isolation (autouse)

_real_connect = socket.socket.connect
_LOCAL = {"127.0.0.1", "::1", "localhost"}


@pytest.fixture(autouse=True)
def no_network(request, monkeypatch):
    """Only loopback connections (the app's own server in the integration/UI tests)."""
    if "live" in request.keywords:
        return

    def guarded(sock, address):
        host = address[0] if isinstance(address, tuple) else address
        if sock.family == socket.AF_UNIX or host in _LOCAL:
            return _real_connect(sock, address)
        raise RuntimeError(f"Network call to {address!r} blocked in tests: use the fake_http / fake_claude fixtures")
    monkeypatch.setattr(socket.socket, "connect", guarded)


@pytest.fixture(autouse=True)
def clean_env(request, monkeypatch):
    if "live" in request.keywords:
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
    if "live" in request.keywords or "pipeline" not in sys.modules:
        return
    p = sys.modules["pipeline"]

    def blocked(*_a, **_k):
        raise RuntimeError("Real Claude call blocked in tests: use the fake_claude fixture")
    monkeypatch.setattr(p, "client", blocked)
    monkeypatch.setattr(p, "_claude_bin", blocked)


# ---------------------------------------------------------------- recorded data

def load(rel: str):
    """A recorded payload from tests/data (JSON), without its '_comment'."""
    data = json.loads((DATA / rel).read_text())
    if isinstance(data, dict):
        data.pop("_comment", None)
    return data


@pytest.fixture
def recorded():
    return load


def png_bytes(color=(200, 120, 80), size=(16, 16)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def data_url(color=(10, 200, 10)) -> str:
    return "data:image/png;base64," + base64.b64encode(png_bytes(color)).decode()


# ---------------------------------------------------------------- fake HTTP for the sources

class FakeHTTP:
    """Replaces sources.get_json (the only way the adapters reach the APIs) and pipeline._fetch (thumbnails).
    Routes: (regex on the URL, payload | callable(url, headers) -> payload | Exception)."""

    def __init__(self):
        self.routes: list[tuple[re.Pattern, object]] = []
        self.calls: list[tuple[str, dict]] = []
        self.thumb_calls: list[str] = []
        self.broken_thumbs: set[str] = set()

    def add(self, pattern: str, payload) -> "FakeHTTP":
        self.routes.insert(0, (re.compile(pattern), payload))   # later routes win
        return self

    def get_json(self, url, headers=None, retries=3):
        self.calls.append((url, dict(headers or {})))
        for pat, payload in self.routes:
            if pat.search(url):
                if isinstance(payload, Exception):
                    raise payload
                return payload(url, headers or {}) if callable(payload) else json.loads(json.dumps(payload))
        raise AssertionError(f"FakeHTTP: no route for {url}")

    def fetch(self, url):
        self.thumb_calls.append(url)
        return None if url in self.broken_thumbs or not url else png_bytes()

    def urls(self, part: str = "") -> list[str]:
        return [u for u, _ in self.calls if part in u]


def default_routes(http: FakeHTTP) -> FakeHTTP:
    """The three sources answering with the recorded payloads in tests/data/http."""
    http.add(r"api\.sketchfab\.com/v3/search", load("http/sketchfab_search_p1.json"))
    http.add(r"api\.sketchfab\.com/v3/search.*PAGE2", load("http/sketchfab_search_p2.json"))
    http.add(r"api\.poly\.pizza/", load("http/polypizza_search.json"))
    http.add(r"api\.polyhaven\.com/assets", load("http/polyhaven_assets.json"))
    http.add(r"api\.polyhaven\.com/search", load("http/polyhaven_search.json"))
    return http


@pytest.fixture
def fake_http(monkeypatch):
    import sources
    http = default_routes(FakeHTTP())
    monkeypatch.setattr(sources, "get_json", http.get_json)
    if "pipeline" in sys.modules:
        monkeypatch.setattr(sys.modules["pipeline"], "_fetch", http.fetch)
    return http


# ---------------------------------------------------------------- fake Claude

_CANDIDATE = re.compile(r'^Candidate (\d+): "(.*)" \(')


class FakeClaude:
    """Stands in for pipeline.claude_json: answers by the JSON schema asked for, from recorded answers.
      brief   -> data/claude/brief_<scenario>.json ('sources' trimmed to the schema's enum)
      scores  -> one entry per 'Candidate N: "name"' block, from data/claude/score_rules.json
      other   -> self.answers[<first required key>] (set by the test), else an error
    Every call is kept in .calls as (kind, content, schema). .fail_next(n) makes the next n calls raise."""

    def __init__(self, scenario: str = "character"):
        self.scenario = scenario
        self.rules = load("claude/score_rules.json")
        self.answers: dict[str, object] = {}
        self.calls: list[tuple[str, list, dict]] = []
        self._fail = 0

    def fail_next(self, n: int = 1, exc: Exception | None = None):
        self._fail, self._exc = n, exc or RuntimeError("fake Claude: timeout")

    def score_for(self, name: str) -> dict:
        low = name.lower()
        for rule in self.rules["rules"]:
            if rule["match"] in low:
                return {k: v for k, v in rule.items() if k != "match"}
        return dict(self.rules["default"])

    def __call__(self, content, schema, max_tokens=16000, effort="medium"):
        props = schema.get("properties", {})
        kind = "brief" if "style_name" in props else "scores" if "scores" in props else \
            (schema.get("required") or ["?"])[0]
        self.calls.append((kind, content, schema))
        if self._fail:
            self._fail -= 1
            raise self._exc
        if kind == "brief":
            brief = load(f"claude/brief_{self.scenario}.json")
            allowed = props["sources"]["items"].get("enum", [])
            brief["sources"] = [s for s in brief["sources"] if s in allowed]
            return brief
        if kind == "scores":
            out = []
            for block in content:
                m = _CANDIDATE.match(block.get("text", "")) if block.get("type") == "text" else None
                if m:
                    out.append({"index": int(m.group(1)), **self.score_for(m.group(2))})
            return {"scores": out}
        if kind in self.answers:
            ans = self.answers[kind]
            return ans(content, schema) if callable(ans) else json.loads(json.dumps(ans))
        raise AssertionError(f"FakeClaude: no recorded answer for schema {kind!r}")

    def count(self, kind: str) -> int:
        return sum(1 for k, _, _ in self.calls if k == kind)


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


def make_candidate(uid="sketchfab:x1", source="sketchfab", name="Thing", **over) -> dict:
    """A search result as the pipeline returns it (sources.candidate + scoring fields)."""
    c = {"uid": uid, "source": source, "source_label": {"sketchfab": "Sketchfab", "polypizza": "Poly Pizza",
                                                         "polyhaven": "Poly Haven"}.get(source, source),
         "name": name, "url": f"https://example.org/{uid}", "embed": None, "thumb": "https://media.example/t.jpg",
         "thumb_small": "https://media.example/t.jpg", "author": "Ann", "license": "by",
         "license_label": "CC Attribution", "attribution_required": True, "credit": f'"{name}" by Ann',
         "faces": 1000, "animated": False, "popularity": 0, "queries": ["q"], "score": 7, "reason": "ok",
         "ip_risk": False, "riggable": False, "rig_kind": "none"}
    c.update(over)
    return c


@pytest.fixture
def candidate():
    return make_candidate
