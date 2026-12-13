"""The HTTP API (server.py) end to end over a real socket on 127.0.0.1:8780, with the fake Claude and fake source
APIs (live mode) or the recorded demo (demo mode). Covers every route, input validation and job polling.
Priority 2 (F6, F7, F9) and the P1 rules seen through the API (licences, IP flag, credits)."""

from __future__ import annotations

import json
import socket

import pytest

import server
from qa_support import QA_PORT, data_url

SEARCH = {"description": "chunky low poly toy characters", "subject": "heroes", "licenses": ["cc0", "by", "free-st"],
          "sources": [], "max_candidates": 72}


@pytest.fixture
def live(http_server, fake_claude, fake_http, monkeypatch):
    """Live mode with every source available (fakes behind them)."""
    monkeypatch.setenv("POLYPIZZA_API_KEY", "test-key")
    return http_server


def raw_request(data: bytes) -> bytes:
    """Send bytes as they are (for malformed requests urllib won't build) and return the raw answer."""
    with socket.create_connection(("127.0.0.1", QA_PORT), timeout=5) as s:
        s.sendall(data)
        chunks = []
        while True:
            try:
                b = s.recv(65536)
            except (ConnectionResetError, TimeoutError):
                break
            if not b:
                break
            chunks.append(b)
    return b"".join(chunks)


def status_of(answer: bytes) -> int | None:
    return int(answer.split()[1]) if answer.startswith(b"HTTP/") else None


# ---------------------------------------------------------------- static routes and config

def test_page_is_served(http_server):
    for path in ("/", "/index.html"):
        status, body, headers = http_server.get(path)
        assert status == 200 and headers["Content-Type"].startswith("text/html")
        assert b"<title>" in body and b"StyleMatch" in body


def test_config_in_live_mode(http_server, monkeypatch):
    status, cfg, _ = http_server.get("/api/config")
    assert status == 200
    assert set(cfg) >= {"sources", "backend", "clips", "sketchfab_download", "blender", "demo"}
    assert cfg["demo"] is None and cfg["sketchfab_download"] is False
    assert cfg["sources"] == {"sketchfab": True, "polypizza": False, "polyhaven": True}   # no Poly Pizza key
    assert cfg["clips"]["clips"] and cfg["clips"]["default"]
    monkeypatch.setenv("POLYPIZZA_API_KEY", "k")
    monkeypatch.setenv("SKETCHFAB_API_TOKEN", "t")
    cfg = http_server.get("/api/config")[1]
    assert cfg["sources"]["polypizza"] is True and cfg["sketchfab_download"] is True


def test_config_does_not_leak_keys(http_server, monkeypatch):
    monkeypatch.setenv("POLYPIZZA_API_KEY", "secret-pp-key")
    monkeypatch.setenv("SKETCHFAB_API_TOKEN", "secret-sf-token")
    _, body, _ = http_server.request("GET", "/api/config")
    assert "secret" not in json.dumps(body)


@pytest.mark.parametrize("method, path", [("GET", "/nope"), ("GET", "/api"), ("GET", "/api/reexport"),
                                          ("POST", "/api/reexport"), ("POST", "/"), ("POST", "/api/config")])
def test_unknown_routes_are_404_json(http_server, method, path):
    status, body, _ = http_server.request(method, path, body={} if method == "POST" else None)
    assert status == 404 and body == {"error": "not found"}


# ---------------------------------------------------------------- search through the API (live mode, fakes)

def test_search_job_from_post_to_results(live, fake_claude):
    status, resp, _ = live.post("/api/jobs", SEARCH)
    assert status == 200 and resp["id"].isalnum()
    job = live.wait_job(resp["id"])
    assert job["status"] == "done" and job["error"] is None and job["log"][0].startswith("Analyzing")
    res = job["result"]
    assert res["results"] and all(r["license"] in ("cc0", "by", "free-st") for r in res["results"])
    assert all(r["credit"] and r["author"] and r["url"] for r in res["results"])        # export needs these
    assert all(r["attribution_required"] == (r["license"] == "by") for r in res["results"])
    assert fake_claude.count("brief") == 1


def test_search_request_is_clamped_and_filtered(live, monkeypatch):
    seen = {}
    monkeypatch.setattr(server.pipeline, "run", lambda params, log: seen.setdefault("p", params))
    body = {"description": "x" * 5000, "subject": "s" * 900, "max_candidates": 9999, "deep": True, "max_faces": "2500",
            "images": [data_url(), "https://evil.example/x.png", 42, "data:text/html,<b>"] + [data_url()] * 10,
            "licenses": ["cc0", 7], "sources": ["polyhaven"]}
    live.wait_job(live.post("/api/jobs", body)[1]["id"])
    p = seen["p"]
    assert len(p["description"]) == 4000 and len(p["subject"]) == 500
    assert p["max_candidates"] == 150 and p["pages"] == 2 and p["max_faces"] == 2500
    assert len(p["images"]) == server.MAX_IMAGES and all(i.startswith("data:image/") for i in p["images"])
    assert p["licenses"] == ["cc0", "7"] and p["sources"] == ["polyhaven"]
    seen.clear()
    live.wait_job(live.post("/api/jobs", {"description": "x", "max_candidates": 1})[1]["id"])
    assert seen["p"]["max_candidates"] == 12 and seen["p"]["pages"] == 1 and seen["p"]["max_faces"] is None


@pytest.mark.parametrize("body", [{}, {"description": "   "}, {"images": ["not-a-data-url"]}, {"description": ""}])
def test_search_needs_a_description_or_an_image(live, body):
    status, resp, _ = live.post("/api/jobs", body)
    assert status == 400 and "description" in resp["error"]


def test_search_with_only_a_reference_image_is_accepted(live):
    status, resp, _ = live.post("/api/jobs", {"images": [data_url()]})
    assert status == 200 and live.wait_job(resp["id"])["status"] == "done"


def test_invalid_json_is_400(live):
    status, resp, _ = live.request("POST", "/api/jobs", raw=b"{not json")
    assert status == 400 and resp == {"error": "invalid JSON"}


def test_body_over_the_limit_is_413_without_reading_it(live):
    answer = raw_request(b"POST /api/jobs HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                         b"Content-Length: %d\r\n\r\n{}" % (server.MAX_BODY + 1))
    assert status_of(answer) == 413 and b"request too large" in answer


def body_of(answer: bytes) -> dict:
    return json.loads(answer.split(b"\r\n\r\n", 1)[1])


def post_raw(path: str, payload: bytes, length: bytes | None = None) -> bytes:
    length = str(len(payload)).encode() if length is None else length
    return raw_request(b"POST " + path.encode() + b" HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                       b"Content-Length: " + length + b"\r\n\r\n" + payload)


# BUG-05 (closed by DEV at 11:25, verified by QA): wrongly typed input used to raise inside the handler and drop
# the connection with no answer. Each case now must get a 400 with a JSON error, start no job, and leave the
# server answering.

@pytest.mark.bug("BUG-05")
@pytest.mark.parametrize("body, error", [
    ({"description": "x", "max_faces": "lots"}, "must be numbers"),
    ({"description": "x", "max_candidates": "many"}, "must be numbers"),
    ({"description": "x", "max_candidates": None}, "must be numbers"),
    ([1, 2, 3], "must be a JSON object"),
    ("just a string", "must be a JSON object"),
    (None, "must be a JSON object"),
    # widened by DEV's fix: a string instead of a list used to be iterated letter by letter
    ({"description": "x", "licenses": "cc0"}, "licenses must be a list"),
    ({"description": "x", "sources": "sketchfab"}, "sources must be a list"),
    ({"description": "x", "images": {"a": 1}}, "images must be a list"),
    ({"description": "x", "licenses": 5}, "licenses must be a list"),
])
def test_wrongly_typed_input_gets_a_400_not_a_dropped_connection(live, body, error):
    answer = post_raw("/api/jobs", json.dumps(body).encode())
    assert status_of(answer) == 400, answer[:200]
    assert error in body_of(answer)["error"]
    assert server.JOBS == {}                                    # nothing was started
    assert live.get("/api/config")[0] == 200                    # and the server still answers


@pytest.mark.bug("BUG-05")
@pytest.mark.parametrize("length", [b"abc", b"-5", b"1.5"])
def test_invalid_content_length_gets_a_400(live, length):
    """A negative length was added by DEV's fix: read(-5) would wait for the client to close."""
    answer = post_raw("/api/jobs", b"{}", length=length)
    assert status_of(answer) == 400, answer[:200]
    assert body_of(answer) == {"error": "invalid Content-Length"}


@pytest.mark.bug("BUG-05")
def test_a_body_that_is_not_utf8_gets_a_400(live):
    answer = post_raw("/api/jobs", b'{"description": "\xff\xfe"}')
    assert status_of(answer) == 400 and "error" in body_of(answer)


@pytest.mark.bug("BUG-05")
@pytest.mark.parametrize("path, body", [
    ("/api/animate", {"candidate": 5}),
    ("/api/animate", {"candidate": "polypizza:TFlEjNafR1"}),
    ("/api/favourites", {"model": 5}),
    ("/api/judge", {"pool_id": 5, "uid": "x", "verdict": "good"}),
])
def test_other_routes_answer_400_to_wrongly_typed_fields(live, path, body):
    """DEV's catch-all: a TypeError/ValueError/AttributeError while routing becomes a 400, on every route."""
    answer = post_raw(path, json.dumps(body).encode())
    assert status_of(answer) == 400, answer[:300]
    assert body_of(answer)["error"]
    assert server.JOBS == {}


def test_failed_search_job_reports_the_error(live, monkeypatch):
    def boom(params, log):
        log("Analyzing the style with Claude…")
        raise RuntimeError("claude CLI failed (exit 1): Not logged in")
    monkeypatch.setattr(server.pipeline, "run", boom)
    job = live.wait_job(live.post("/api/jobs", SEARCH)[1]["id"])
    assert job["status"] == "error" and job["error"] == "RuntimeError: claude CLI failed (exit 1): Not logged in"
    assert job["log"] == ["Analyzing the style with Claude…"]


def test_unknown_job_is_404(http_server):
    status, body, _ = http_server.get("/api/jobs/doesnotexist")
    assert status == 404 and body == {"error": "no such job"}


# ---------------------------------------------------------------- score more, judge

def test_score_more_and_judge_through_the_api(live):
    first = live.run_job("/api/jobs", {**SEARCH, "max_candidates": 12})["result"]
    uid = first["results"][0]["uid"]
    status, resp, _ = live.post("/api/judge", {"pool_id": first["pool_id"], "uid": uid, "verdict": "good"})
    assert status == 200 and resp == {"ok": True, "judged": 1}
    status, resp, _ = live.post("/api/judge", {"pool_id": first["pool_id"], "uid": uid, "verdict": "maybe"})
    assert resp["judged"] == 0                                   # anything else clears the verdict
    more = live.run_job("/api/more", {"pool_id": first["pool_id"], "n": "not a number"})
    assert more["status"] in ("done", "error")                  # n falls back to 72; never a crash
    if more["status"] == "error":
        assert "has been scored" in more["error"]


@pytest.mark.parametrize("pool_id", ["", "../etc", "a b"])
def test_score_more_rejects_bad_search_ids(http_server, pool_id):
    status, body, _ = http_server.post("/api/more", {"pool_id": pool_id})
    assert status == 400 and body["error"] == "Unknown search."


def test_score_more_of_a_forgotten_search_fails_as_a_job(http_server):
    job = http_server.run_job("/api/more", {"pool_id": "abc123"})
    assert job["status"] == "error" and "no longer in memory" in job["error"]


def test_judge_unknown_search_is_400(http_server):
    status, body, _ = http_server.post("/api/judge", {"pool_id": "nope", "uid": "x", "verdict": "good"})
    assert status == 400 and "no longer in memory" in body["error"]


# ---------------------------------------------------------------- favourites

def test_favourites_round_trip(http_server, candidate, app_dirs):
    assert http_server.get("/api/favourites")[1] == {"favourites": []}
    a, b = candidate("sketchfab:a", name="A"), candidate("polypizza:b", source="polypizza", name="B")
    http_server.post("/api/favourites", {"model": a, "style": "Toy"})
    status, resp, _ = http_server.post("/api/favourites", {"action": "add", "model": b})
    assert status == 200 and [f["uid"] for f in resp["favourites"]] == ["polypizza:b", "sketchfab:a"]
    resp = http_server.post("/api/favourites", {"action": "remove", "uid": "polypizza:b"})[1]
    assert [f["uid"] for f in resp["favourites"]] == ["sketchfab:a"]
    assert http_server.get("/api/favourites")[1]["favourites"][0]["style"] == "Toy"
    assert json.loads((app_dirs / "favourites.json").read_text())[0]["uid"] == "sketchfab:a"   # in the data dir


@pytest.mark.parametrize("model", [None, {}, {"uid": "no-colon"}, "sketchfab:a", [1]])
def test_favourites_reject_what_is_not_a_model(http_server, model):
    status, body, _ = http_server.post("/api/favourites", {"model": model})
    assert status == 400 and body["error"] == "not a model"


# ---------------------------------------------------------------- animation routes: validation

@pytest.mark.parametrize("cand", [{}, {"source": "polyhaven", "uid": "polyhaven:x"}, {"source": "evil"}])
def test_animate_refuses_models_that_cannot_be_downloaded(http_server, cand):
    status, body, _ = http_server.post("/api/animate", {"candidate": cand})
    assert status == 400 and "can't be downloaded" in body["error"]


def test_animate_starts_a_job_and_sanitises_the_request(http_server, monkeypatch, candidate):
    seen = {}
    import animate
    monkeypatch.setattr(animate, "run", lambda params, log: seen.setdefault("p", params))
    cand = candidate("polypizza:x", source="polypizza")
    job = http_server.run_job("/api/animate", {"candidate": cand, "clips": ["Idle", 5, None, "Walk"] + ["Run"] * 100,
                                               "manual_markers": "yes", "engine": "other", "rigger": "x"})
    assert job["status"] == "done"
    p = seen["p"]
    assert p["clips"][:2] == ["Idle", "Walk"] and len(p["clips"]) == 60 and p["manual_markers"] is True
    assert set(p) == {"candidate", "clips", "manual_markers"}          # retired options are not passed on


def test_animate_failure_is_a_readable_job_error(http_server, candidate):
    """Live mode, no Sketchfab token: the job fails with the fix, nothing is downloaded."""
    job = http_server.run_job("/api/animate", {"candidate": candidate("sketchfab:abc", name="Hero")})
    assert job["status"] == "error" and "SKETCHFAB_API_TOKEN" in job["error"]
    job = http_server.run_job("/api/animate", {"candidate": candidate("polypizza:abc", source="polypizza")})
    assert job["status"] == "error" and "no download link" in job["error"]


@pytest.mark.parametrize("path", ["/api/rig_manual", "/api/clips", "/api/rig_fingers"])
@pytest.mark.parametrize("work_id", ["", "../work", "abc/def", "doesnotexist", 12345])
def test_job_edit_routes_reject_unknown_work_ids(http_server, path, work_id):
    status, body, _ = http_server.post(path, {"work_id": work_id})
    assert status == 400 and body["error"] == "Unknown animation job."


@pytest.mark.parametrize("path", ["/api/rig_markers?work_id=", "/api/rig_markers?work_id=..%2F..",
                                  "/api/fingers?work_id=nope", "/api/fingers?work_id=a%2Fb"])
def test_marker_reads_reject_unknown_work_ids(http_server, path):
    status, body, _ = http_server.get(path)
    assert status == 400 and body["error"] == "Unknown animation job."


@pytest.mark.parametrize("path", ["/work/abc/server.py", "/work/abc/../../server.py", "/work/../server.py",
                                  "/work/abc/animated.glb", "/work/a.b/front.png", "/demo/../server.py",
                                  "/demo/cool-banana-guy/model.glb", "/demo/cool-banana-guy/character.json",
                                  "/demo/x/thumb.webp"])
def test_file_routes_only_serve_known_files(http_server, path):
    assert http_server.get(path)[0] == 404


def test_work_files_are_served_with_their_type(http_server, app_dirs):
    d = app_dirs / "work" / "abc123"
    d.mkdir()
    (d / "animated.glb").write_bytes(b"glTF")
    (d / "front.png").write_bytes(b"\x89PNG")
    status, body, headers = http_server.get("/work/abc123/animated.glb?v=1")
    assert status == 200 and body == b"glTF" and headers["Content-Type"] == "model/gltf-binary"
    assert http_server.get("/work/abc123/front.png")[2]["Content-Type"] == "image/png"


def test_marker_reads_of_a_job_without_markers_answer_an_error(http_server, app_dirs):
    (app_dirs / "work" / "abc123").mkdir()
    status, body, _ = http_server.get("/api/rig_markers?work_id=abc123")
    assert status == 200 and "error" in body


# ---------------------------------------------------------------- demo mode through the API

DEMO_CHARS = {"polypizza:TFlEjNafR1": "cool-banana-guy", "polypizza:83DpVkzvWk": "human-dude-guy"}


def test_demo_config(http_server, demo_on):
    cfg = http_server.get("/api/config")[1]
    assert cfg["demo"]["recorded"] and cfg["demo"]["request"]["description"]
    assert sorted(cfg["demo"]["characters"]) == ["Cool Bannana Guy", "Human Dude Guy"]
    assert cfg["sources"] == {"sketchfab": True, "polypizza": True, "polyhaven": True}


def test_demo_search_returns_the_recording_without_claude_or_network(http_server, demo_on, fake_claude, fake_http):
    job = http_server.run_job("/api/jobs", {"description": "anything", "licenses": [], "sources": []})
    res = job["result"]
    assert job["status"] == "done" and res["demo"] is True and len(res["results"]) == 37
    assert fake_claude.calls == [] and fake_http.calls == [] and fake_http.thumb_calls == []
    assert any("DEMO MODE" in line for line in job["log"])
    chars = {r["uid"]: r for r in res["results"] if r["demo_character"]}
    assert set(chars) == set(DEMO_CHARS)
    for uid, slug in DEMO_CHARS.items():
        assert chars[uid]["thumb"] == f"/demo/{slug}/thumb.webp" and chars[uid]["license"] == "cc0"
    assert res["remaining"] == 0 and res["ip_flagged"] == sum(r["ip_risk"] for r in res["results"])


@pytest.mark.parametrize("licenses, sources_, allowed_lic, allowed_src", [
    (["cc0"], [], {"cc0"}, {"sketchfab", "polypizza", "polyhaven"}),
    (["by"], ["sketchfab"], {"by"}, {"sketchfab"}),
    (["free-st", "cc0"], ["polypizza"], {"cc0"}, {"polypizza"}),
])
def test_demo_search_honours_licence_and_source_filters(http_server, demo_on, licenses, sources_, allowed_lic,
                                                        allowed_src):
    res = http_server.run_job("/api/jobs", {"description": "x", "licenses": licenses, "sources": sources_})["result"]
    assert res["results"]
    assert {r["license"] for r in res["results"]} <= allowed_lic and {r["source"] for r in res["results"]} <= allowed_src


def test_demo_credits_are_complete(http_server, demo_on):
    res = http_server.run_job("/api/jobs", {"description": "x"})["result"]
    for r in res["results"]:
        assert r["author"] and r["url"].startswith("https://") and r["credit"]
        if r["license"] == "by":
            assert r["attribution_required"] and r["author"] in r["credit"] and r["url"] in r["credit"]


def test_demo_thumbnails_are_served(http_server, demo_on):
    for slug in DEMO_CHARS.values():
        status, body, headers = http_server.get(f"/demo/{slug}/thumb.webp")
        assert status == 200 and headers["Content-Type"] == "image/webp" and body[8:12] == b"WEBP"


def test_demo_score_more_explains_itself(http_server, demo_on):
    res = http_server.run_job("/api/jobs", {"description": "x"})["result"]
    job = http_server.run_job("/api/more", {"pool_id": res["pool_id"]})
    assert job["status"] == "error" and "Demo mode" in job["error"] and "needs Claude" in job["error"]


def test_demo_judge_works_on_the_recording(http_server, demo_on, app_dirs):
    res = http_server.run_job("/api/jobs", {"description": "x"})["result"]
    status, body, _ = http_server.post("/api/judge", {"pool_id": res["pool_id"], "uid": res["results"][0]["uid"],
                                                      "verdict": "bad"})
    assert status == 200 and body["judged"] == 1
    assert (app_dirs / "judgments" / f"{res['pool_id']}.json").exists()


def test_demo_animate_only_accepts_bundled_characters(http_server, demo_on, monkeypatch):
    import animate
    monkeypatch.setattr(animate, "run", lambda params, log: {"ok": params["candidate"]["uid"]})
    res = http_server.run_job("/api/jobs", {"description": "x"})["result"]
    other = next(r for r in res["results"] if r["animatable"] and not r["demo_character"])
    status, body, _ = http_server.post("/api/animate", {"candidate": other})
    assert status == 400 and "bundled demo characters" in body["error"]
    for uid in DEMO_CHARS:
        cand = next(r for r in res["results"] if r["uid"] == uid)
        assert http_server.run_job("/api/animate", {"candidate": cand})["result"] == {"ok": uid}


# ---------------------------------------------------------------- the real entry point (subprocess)

def test_server_process_in_demo_mode_uses_the_data_dir(tmp_path):
    """`python server.py --demo` with PORT and STYLEMATCH_DATA_DIR (DEV's hooks): favourites go to the data dir."""
    from qa_support import Api, start_app_process, stop_app_process
    proc, base = start_app_process(tmp_path, "--demo")
    try:
        api = Api(base)
        cfg = api.get("/api/config")[1]
        assert cfg["demo"] and cfg["clips"]["clips"]
        res = api.run_job("/api/jobs", {"description": "x"})["result"]
        api.post("/api/favourites", {"model": res["results"][0], "style": res["brief"]["style_name"]})
        assert json.loads((tmp_path / "favourites.json").read_text())[0]["uid"] == res["results"][0]["uid"]
    finally:
        stop_app_process(proc)
    out = (tmp_path / "server.log").read_text()
    assert "DEMO MODE" in out and f"running on http://localhost:{QA_PORT}" in out


def test_server_process_refuses_a_busy_port(tmp_path):
    from qa_support import start_app_process, stop_app_process
    proc, _ = start_app_process(tmp_path, "--demo")
    try:
        import subprocess
        import sys
        import os
        from qa_support import ROOT
        env = {**os.environ, "PORT": str(QA_PORT), "STYLEMATCH_DATA_DIR": str(tmp_path)}
        second = subprocess.run([sys.executable, str(ROOT / "server.py"), "--demo"], cwd=ROOT, env=env,
                                capture_output=True, text=True, timeout=20)
        assert second.returncode != 0 and "already in use" in second.stderr
    finally:
        stop_app_process(proc)
