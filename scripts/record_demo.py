"""Make the demo-mode files from live runs (needs Claude and, for Poly Pizza, POLYPIZZA_API_KEY).

1. Record a search, through a running live server (./run.sh, not --demo):
     .venv/bin/python scripts/record_demo.py search --server http://localhost:8765 \\
         --description "chunky low-poly cartoon characters" --subject "cartoon characters" \\
         --characters polypizza:TFlEjNafR1,polypizza:83DpVkzvWk
   Runs the search exactly as the page does (POST /api/jobs) and saves the result to demo/search.json. Demo
   characters the search didn't score are fetched from Poly Pizza and scored against the same brief (one more
   Claude call), so every bundled character is in the results.

2. Record a character, after animating it in live mode (the job id is the folder in work/):
     .venv/bin/python scripts/record_demo.py character <work_id> <slug>
   Copies the downloaded model, its thumbnail and what Claude decided (orientation, joint markers, finger
   marks) to demo/characters/<slug>/. Only use models whose license allows redistribution (CC0 or CC BY,
   credited in demo/CREDITS.md).
   --dest DIR writes it to a local folder outside the repository instead (for STYLEMATCH_DEMO_EXTRA): the only
   place a model that may not be redistributed (Sketchfab Free Standard) can go. --no-fingers records the hand
   as one piece (a mitten), whatever the live run decided.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DEMO = ROOT / "demo"


def _http_json(url: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def _polypizza_candidate(uid: str) -> dict:
    import sources
    key = sources.polypizza_key()
    if not key:
        raise SystemExit("POLYPIZZA_API_KEY is needed to fetch the demo characters' metadata.")
    mid = uid.split(":", 1)[1]
    m = sources.get_json(f"{sources.POLYPIZZA_API}/model/{mid}", headers={"x-auth-token": key})
    lic = sources.classify_license(str(m.get("Licence", "")))
    if not lic:
        raise SystemExit(f"{uid}: license {m.get('Licence')!r} isn't allowed.")
    c = sources.candidate("polypizza", mid, m.get("Title"), f"https://poly.pizza/m/{mid}", m.get("Thumbnail"),
                          (m.get("Creator") or {}).get("Username", ""), lic[0], lic[1], m.get("Tri Count"), m.get("Likes", 0))
    c["animated"] = bool(m.get("Animated"))
    c["download"] = m.get("Download")
    if m.get("Attribution"):
        c["credit"] = m["Attribution"]
    return c


def record_search(a) -> None:
    import pipeline
    req = {"description": a.description, "subject": a.subject, "images": [], "licenses": ["cc0", "by", "free-st"],
           "sources": ["sketchfab", "polypizza", "polyhaven"], "max_faces": None, "max_candidates": a.n, "deep": False}
    job = _http_json(a.server + "/api/jobs", req)["id"]
    print("search job", job)
    while True:
        time.sleep(2)
        s = _http_json(f"{a.server}/api/jobs/{job}")
        if s["status"] != "running":
            break
    print("\n".join(s["log"]))
    if s["status"] != "done":
        raise SystemExit(s["error"])
    res = s["result"]
    have = {c["uid"] for c in res["results"]}
    missing = [u for u in (a.characters.split(",") if a.characters else []) if u and u not in have]
    if missing:
        print("scoring the demo characters the search didn't reach:", ", ".join(missing))
        cands = [_polypizza_candidate(u) for u in missing]
        scored = pipeline.score_candidates(cands, res["brief"], [], a.subject, log=print)
        pipeline._mark_animatable(scored, res["brief"])
        for c in scored:
            c["added_for_demo"] = True   # not found by the search itself; scored against the same brief
        res["results"] += scored
        res["results"].sort(key=lambda c: (not c["ip_risk"], c["score"], c["popularity"]), reverse=True)
    for k in ("pool_id", "remaining"):
        res.pop(k, None)
    out = {"recorded": time.strftime("%Y-%m-%d"), "request": {k: req[k] for k in ("description", "subject", "max_candidates")},
           "summary": res}
    DEMO.mkdir(exist_ok=True)
    (DEMO / "search.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(f"saved demo/search.json: {len(res['results'])} results")


def record_character(a) -> None:
    import assets
    job = assets.WORK / a.work_id
    load = lambda n: json.loads((job / n).read_text())  # noqa: E731
    cand, rig = load("request.json")["candidate"], load("rig.json")
    fingers = load("fingers.json") if (job / "fingers.json").exists() else {"kind": "none"}
    if a.no_fingers:
        fingers = {"kind": "none", "hand": "mitten", "problem": "fingers are one solid piece (set by hand)"}
    base = Path(a.dest).resolve() if a.dest else DEMO / "characters"
    if base.is_relative_to(ROOT) and cand.get("license") not in ("cc0", "by"):
        raise SystemExit(f"{cand['name']}: license {cand.get('license_label')} can't be bundled; "
                         "use --dest with a folder outside the repository.")
    dest = base / a.slug
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(assets.WORK / rig["model"], dest / "model.glb")
    if cand.get("thumb"):
        with urllib.request.urlopen(urllib.request.Request(cand["thumb"], headers={"User-Agent": "StyleMatchLite"}),
                                    timeout=30) as r:
            (dest / ("thumb.webp" if cand["thumb"].endswith(".webp") else "thumb.png")).write_bytes(r.read())
    data = {"candidate": {k: cand.get(k) for k in ("uid", "source", "name", "url", "author", "license", "license_label",
                                                   "credit", "faces")},
            "license": cand.get("license_label"),
            "recorded_from_job": a.work_id, "recorded": time.strftime("%Y-%m-%d"),
            "extra_yaw": rig.get("extra_yaw", 0), "roll": rig.get("roll", 0.0),
            "markers_px": rig["markers_px"], "held_px": rig.get("held_px"),
            "fingers": {k: fingers.get(k) for k in ("kind", "px", "issues", "hand", "problem") if k in fingers}}
    (dest / "character.json").write_text(json.dumps(data, indent=1, ensure_ascii=False))
    print(f"saved {dest}: {cand['name']} by {cand.get('author')} ({cand.get('license_label')})")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search")
    s.add_argument("--server", default="http://localhost:8765")
    s.add_argument("--description", required=True)
    s.add_argument("--subject", default="")
    s.add_argument("--characters", default="", help="comma-separated uids of the demo characters")
    s.add_argument("-n", type=int, default=36, help="models to score")
    c = sub.add_parser("character")
    c.add_argument("work_id")
    c.add_argument("slug")
    c.add_argument("--dest", help="a local folder outside the repository (for STYLEMATCH_DEMO_EXTRA)")
    c.add_argument("--no-fingers", action="store_true", help="record the hands as one piece (mittens)")
    a = p.parse_args()
    record_search(a) if a.cmd == "search" else record_character(a)


if __name__ == "__main__":
    main()
