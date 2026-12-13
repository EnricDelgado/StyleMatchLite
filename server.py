"""Tiny local web server for StyleMatch Lite. Run: python server.py [--demo]  ->  http://localhost:8765"""

from __future__ import annotations

import json
import os
import threading
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).parent

# Load local settings (API keys, model choice...) from .env BEFORE importing the modules that
# read them at import time. Real environment variables take precedence; empty values are skipped.
_env = ROOT / ".env"
if _env.exists():
    for _line in _env.read_text().splitlines():
        if "=" in _line and not _line.lstrip().startswith("#"):
            _k, _v = _line.split("=", 1)
            if _v.strip():
                os.environ.setdefault(_k.strip(), _v.strip())

import sys  # noqa: E402

if "--demo" in sys.argv[1:]:
    os.environ["STYLEMATCH_DEMO"] = "1"

import demo  # noqa: E402  (after .env and --demo: it reads STYLEMATCH_DEMO at import)
import assets  # noqa: E402
import pipeline  # noqa: E402
import sources  # noqa: E402

PORT = int(os.environ.get("PORT", 8765))
MAX_BODY = 60 * 1024 * 1024
MAX_IMAGES = 6

JOBS: dict[str, dict] = {}


def start_job(params: dict, fn=None) -> str:
    fn = fn or pipeline.run
    job_id = uuid.uuid4().hex[:10]
    state = {"status": "running", "log": [], "result": None, "error": None}
    JOBS[job_id] = state

    def log(msg: str):
        state["log"].append(msg)
        print(f"[{job_id}] {msg}", flush=True)

    def work():
        try:
            state["result"] = fn(params, log)
            state["status"] = "done"
        except Exception as e:
            traceback.print_exc()
            state["error"] = f"{type(e).__name__}: {e}"
            state["status"] = "error"

    threading.Thread(target=work, daemon=True).start()
    return job_id


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, (ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/config":
            import animate
            self._json(200, {"sources": demo.sources() if demo.ON else sources.available_sources(),
                             "backend": pipeline.BACKEND, "clips": animate.clip_menu(),
                             "sketchfab_download": bool(assets.sketchfab_token()),
                             "blender": Path(assets.BLENDER).exists(), "demo": demo.info()})
        elif self.path.startswith("/demo/"):
            f = demo.asset(self.path.split("?")[0])
            if not f:
                return self._json(404, {"error": "not found"})
            self._send(200, f.read_bytes(), {".webp": "image/webp", ".png": "image/png"}.get(f.suffix, "application/octet-stream"))
        elif self.path.startswith("/api/rig_markers?"):
            from urllib.parse import parse_qs, urlparse
            import animate
            work_id = parse_qs(urlparse(self.path).query).get("work_id", [""])[0]
            if not work_id.isalnum() or not (assets.WORK / work_id).is_dir():
                return self._json(400, {"error": "Unknown animation job."})
            try:
                self._json(200, animate.rig_markers({"work_id": work_id}))
            except Exception as e:
                self._json(200, {"error": str(e)})
        elif self.path.startswith("/work/"):
            parts = self.path.split("?")[0].split("/")
            if len(parts) != 4 or not parts[2].isalnum() or parts[3] not in ("animated.glb", "front.png", "hand.png", "hand_front.png"):
                return self._json(404, {"error": "not found"})
            f = assets.WORK / parts[2] / parts[3]
            if not f.exists():
                return self._json(404, {"error": "not found"})
            self._send(200, f.read_bytes(), "model/gltf-binary" if f.suffix == ".glb" else "image/png")
        elif self.path.startswith("/api/fingers?"):
            from urllib.parse import parse_qs, urlparse
            import animate
            work_id = parse_qs(urlparse(self.path).query).get("work_id", [""])[0]
            if not work_id.isalnum() or not (assets.WORK / work_id).is_dir():
                return self._json(400, {"error": "Unknown animation job."})
            try:
                self._json(200, animate.finger_marks({"work_id": work_id}))
            except Exception as e:
                self._json(200, {"error": str(e)})
        elif self.path == "/api/favourites":
            import favourites
            self._json(200, {"favourites": favourites.all_()})
        elif self.path.startswith("/api/jobs/"):
            job = JOBS.get(self.path.rsplit("/", 1)[-1])
            self._json(200, job) if job else self._json(404, {"error": "no such job"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path not in ("/api/jobs", "/api/animate", "/api/rig_manual", "/api/clips", "/api/more", "/api/judge",
                             "/api/favourites", "/api/rig_fingers"):
            return self._json(404, {"error": "not found"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._json(400, {"error": "invalid Content-Length"})
        if length < 0:
            return self._json(400, {"error": "invalid Content-Length"})
        if length > MAX_BODY:
            return self._json(413, {"error": "request too large"})
        try:
            body = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self._json(400, {"error": "invalid JSON"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "the request body must be a JSON object"})
        try:
            return self._post(body)
        except (TypeError, ValueError, AttributeError) as e:
            # a field of the wrong type: answer 400 instead of dropping the connection
            return self._json(400, {"error": f"invalid request: {e}"})

    def _post(self, body):
        if self.path == "/api/animate":
            import animate
            cand = body.get("candidate") or {}
            if cand.get("source") not in pipeline.ANIMATABLE_SOURCES:
                return self._json(400, {"error": "This model can't be downloaded for animation."})
            if demo.ON and not demo.character(str(cand.get("uid", ""))):
                return self._json(400, {"error": "Demo mode can only animate the bundled demo characters."})
            params = {
                "candidate": cand,
                "clips": [c for c in body.get("clips", []) if isinstance(c, str)][:60],
                "manual_markers": bool(body.get("manual_markers")),
            }
            return self._json(200, {"id": start_job(params, animate.run)})

        if self.path == "/api/rig_fingers":
            import animate
            work_id = str(body.get("work_id", ""))
            if not work_id.isalnum() or not (assets.WORK / work_id / "fingers.json").exists():
                return self._json(400, {"error": "Unknown animation job."})
            params = {"work_id": work_id, "none": bool(body.get("none")),
                      "fingers": body.get("fingers") if isinstance(body.get("fingers"), list) else [],
                      "thumb": body.get("thumb") if isinstance(body.get("thumb"), list) else [],
                      "thumb_view": body.get("thumb_view")}
            return self._json(200, {"id": start_job(params, animate.set_fingers)})

        if self.path == "/api/favourites":
            import favourites
            try:
                if body.get("action") == "remove":
                    items = favourites.remove(str(body.get("uid", "")))
                else:
                    items = favourites.add(body.get("model"), str(body.get("style", "")))
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            return self._json(200, {"favourites": items})

        if self.path == "/api/judge":
            verdict = body.get("verdict") if body.get("verdict") in ("good", "bad") else None
            try:
                return self._json(200, pipeline.judge(str(body.get("pool_id", "")), str(body.get("uid", "")), verdict))
            except KeyError:
                return self._json(400, {"error": "This search is no longer in memory; run it again to judge it."})

        if self.path == "/api/more":
            pool_id = str(body.get("pool_id", ""))
            if not pool_id.isalnum():
                return self._json(400, {"error": "Unknown search."})
            try:
                n = int(body.get("n", 72))
            except (TypeError, ValueError):
                n = 72
            return self._json(200, {"id": start_job({"pool_id": pool_id, "n": n}, demo.more if demo.ON else pipeline.more)})

        if self.path == "/api/clips":
            import animate
            work_id = str(body.get("work_id", ""))
            if not work_id.isalnum() or not (assets.WORK / work_id / "job.json").exists():
                return self._json(400, {"error": "Unknown animation job."})
            clips = [c for c in body.get("clips", []) if isinstance(c, str)][:60]
            fingers = body.get("fingers") if body.get("fingers") in ("auto", "off") else None
            return self._json(200, {"id": start_job({"work_id": work_id, "clips": clips, "fingers": fingers},
                                                    animate.set_clips)})

        if self.path == "/api/rig_manual":
            import animate
            work_id = str(body.get("work_id", ""))
            job_dir = assets.WORK / work_id
            if not work_id.isalnum() or not ((job_dir / "rig.json").exists() or (job_dir / "job.json").exists()):
                return self._json(400, {"error": "Unknown animation job."})
            action = body.get("action") if body.get("action") in ("rig", "flip") else "rig"
            mode = body.get("mode") if body.get("mode") in ("continue", "fix") else "continue"
            markers = body.get("markers") if isinstance(body.get("markers"), dict) else {}
            params = {"work_id": work_id, "action": action, "mode": mode, "markers": markers,
                      "confirm": bool(body.get("confirm"))}
            return self._json(200, {"id": start_job(params, animate.manual)})

        images = [i for i in body.get("images", []) if isinstance(i, str) and i.startswith("data:image/")][:MAX_IMAGES]
        description = str(body.get("description", ""))[:4000]
        if not images and not description.strip():
            return self._json(400, {"error": "Give a style description, reference images, or both."})
        max_faces = body.get("max_faces")
        for key in ("licenses", "sources", "images"):
            if not isinstance(body.get(key, []), list):
                return self._json(400, {"error": f"{key} must be a list"})
        try:
            max_faces = int(max_faces) if max_faces else None
            max_candidates = max(12, min(150, int(body.get("max_candidates", 72))))
        except (TypeError, ValueError):
            return self._json(400, {"error": "max_faces and max_candidates must be numbers"})
        params = {
            "description": description,
            "subject": str(body.get("subject", ""))[:500],
            "images": images,
            "licenses": [str(l) for l in body.get("licenses", [])],
            "sources": [str(x) for x in body.get("sources", [])],
            "max_faces": max_faces,
            "max_candidates": max_candidates,
            "pages": 2 if body.get("deep") else 1,
        }
        self._json(200, {"id": start_job(params, demo.search if demo.ON else pipeline.run)})

    def log_message(self, fmt, *args):  # keep the console readable
        if not any(p in (args[0] if args else "") for p in ("/api/jobs/",)):
            super().log_message(fmt, *args)


if __name__ == "__main__":
    if demo.ON:
        print("DEMO MODE: recorded search results and bundled characters; no Claude, no API keys, no cost.")
    elif pipeline.BACKEND == "cli":
        print("Claude: the local `claude` command (your Claude Code login) - no API key needed.")
    else:
        print("Claude: the Anthropic API (ANTHROPIC_API_KEY).")
    if not demo.ON and not sources.polypizza_key():
        print("Poly Pizza disabled: set POLYPIZZA_API_KEY (free key from poly.pizza) to enable it.")
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as e:
        if e.errno in (48, 98):  # address already in use (macOS / Linux)
            raise SystemExit(f"Port {PORT} is already in use, probably by StyleMatch Lite started earlier.\n"
                             f"Use ./run.sh (it stops the old one), or start on another port: PORT=8766 ./run.sh")
        raise
    print(f"StyleMatch Lite running on http://localhost:{PORT}" + (" (demo mode)" if demo.ON else ""))
    httpd.serve_forever()
