"""Shared helpers for the StyleMatch Lite tests (imported by the conftest files and the tests themselves).

Kept out of conftest.py on purpose: tests/conftest.py and tests/ui/conftest.py are both modules named
"conftest", so importing helpers "from conftest" would depend on which one pytest loaded last.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(__file__).resolve().parent / "data"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BLENDER = os.environ.get("BLENDER_BIN", "/Applications/Blender.app/Contents/MacOS/Blender")
CREDENTIAL_VARS = ("POLYPIZZA_API_KEY", "SKETCHFAB_API_TOKEN", "ANTHROPIC_API_KEY", "STYLEMATCH_BACKEND",
                   "STYLEMATCH_DEMO", "STYLEMATCH_DATA_DIR")

# ---------------------------------------------------------------- recorded data

def load(rel: str):
    """A recorded payload from tests/data (JSON), without its '_comment'."""
    data = json.loads((DATA / rel).read_text())
    if isinstance(data, dict):
        data.pop("_comment", None)
    return data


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




# ---------------------------------------------------------------- the app's HTTP server

QA_PORT = int(os.environ.get("QA_PORT", 8780))   # the port agreed for QA on the board


class Api:
    """Tiny HTTP client for the app's server: returns (status, parsed JSON or bytes, headers)."""

    def __init__(self, base: str):
        self.base = base

    def request(self, method: str, path: str, body=None, raw: bytes | None = None, headers: dict | None = None,
                timeout: float = 10):
        import urllib.error
        import urllib.request
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                status, payload, hdrs = r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            status, payload, hdrs = e.code, e.read(), dict(e.headers)
        if hdrs.get("Content-Type", "").startswith("application/json"):
            payload = json.loads(payload)
        return status, payload, hdrs

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.request("POST", path, body=body if body is not None else {}, **kw)

    def wait_job(self, job_id: str, timeout: float = 60) -> dict:
        import time
        end = time.time() + timeout
        while time.time() < end:
            status, job, _ = self.get(f"/api/jobs/{job_id}")
            assert status == 200
            if job["status"] != "running":
                return job
            time.sleep(0.05)
        raise AssertionError(f"job {job_id} still running after {timeout} s")

    def run_job(self, path: str, body: dict, timeout: float = 60) -> dict:
        status, resp, _ = self.post(path, body)
        assert status == 200, resp
        return self.wait_job(resp["id"], timeout)


class _NoSleep:
    """The time module, minus sleep (for demo.py only; the global time.sleep stays untouched)."""

    def __init__(self, mod):
        self._mod = mod

    def sleep(self, _s):
        return None

    def __getattr__(self, name):
        return getattr(self._mod, name)


def start_app_process(tmp_dir: Path, *args: str, port: int = QA_PORT, env: dict | None = None):
    """The real entry point: `python server.py [args]` with STYLEMATCH_DATA_DIR=tmp_dir and PORT. Waits until it
    answers /api/config; returns (Popen, base URL). The caller stops it (stop_app_process)."""
    import subprocess
    import time
    import urllib.request
    log = open(tmp_dir / "server.log", "w")
    e = {k: v for k, v in os.environ.items() if k not in CREDENTIAL_VARS}
    e.update({"PORT": str(port), "STYLEMATCH_DATA_DIR": str(tmp_dir), "PYTHONUNBUFFERED": "1"}, **(env or {}))
    proc = subprocess.Popen([sys.executable, str(ROOT / "server.py"), *args], cwd=ROOT, env=e, stdout=log,
                            stderr=subprocess.STDOUT)
    proc.log_file = log
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        if proc.poll() is not None:
            log.close()
            raise RuntimeError(f"server exited: {(tmp_dir / 'server.log').read_text()}")
        try:
            urllib.request.urlopen(base + "/api/config", timeout=1).read()
            return proc, base
        except OSError:
            time.sleep(0.1)
    proc.kill()
    log.close()
    raise RuntimeError("server did not start")


def stop_app_process(proc):
    proc.terminate()
    try:
        proc.wait(5)
    except Exception:
        proc.kill()
    proc.log_file.close()
