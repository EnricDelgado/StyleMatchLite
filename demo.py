"""Demo mode: run StyleMatch Lite with no API keys, no Claude and no cost (./run.sh --demo or STYLEMATCH_DEMO=1).

- Search returns a recorded result set (demo/search.json): a real search made once in live mode, with each
  model's real license, author and credit line, plus the bundled demo characters.
- Animate works on the bundled characters (demo/characters/<slug>/): CC0 models with the orientation, joint
  markers and finger marks recorded from a live run (character.json). Only Blender runs.
Everything else (favourites, CSV export, Good/Bad, Fix rig, Fix fingers, Animations…) works as usual.

scripts/record_demo.py makes these files from live runs.

STYLEMATCH_DEMO_EXTRA (optional) names a local folder with more characters in the same layout (<slug>/
character.json + model.glb). It is for models that may be used but not redistributed (e.g. Sketchfab Free
Standard): they stay on this machine, outside the repository, and are never bundled.
"""

from __future__ import annotations

import copy
import json
import os
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).parent
DIR = ROOT / "demo"
CHAR_DIR = DIR / "characters"
EXTRA_DIR = Path(os.environ["STYLEMATCH_DEMO_EXTRA"]) if os.environ.get("STYLEMATCH_DEMO_EXTRA") else None
ON = (os.environ.get("STYLEMATCH_DEMO") or "").strip().lower() in ("1", "true", "yes", "on")


def _load(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def characters() -> dict[str, dict]:
    """uid -> recorded character data, with "model" (Path) and "slug" added."""
    out = {}
    files = sorted(CHAR_DIR.glob("*/character.json")) + (sorted(EXTRA_DIR.glob("*/character.json")) if EXTRA_DIR else [])
    for f in files:
        data = _load(f)
        model = f.parent / "model.glb"
        if not data or not model.exists():
            continue
        thumb = next((t.name for t in (f.parent / "thumb.webp", f.parent / "thumb.png") if t.exists()), None)
        out[data["candidate"]["uid"]] = {**data, "slug": f.parent.name, "model": model, "thumb": thumb,
                                         "extra": f.parent.parent != CHAR_DIR}
    return out


def character(uid: str) -> dict | None:
    return characters().get(uid)


def recording() -> dict:
    return _load(DIR / "search.json", {}) or {}


def info() -> dict | None:
    """What the page needs to show the demo banner (None when demo mode is off)."""
    if not ON:
        return None
    rec = recording()
    return {"recorded": rec.get("recorded", ""), "request": rec.get("request", {}),
            "characters": [c["candidate"]["name"] for c in characters().values()]}


def sources() -> dict[str, bool]:
    """Every source shows as available: the recording has results from all of them."""
    return {"sketchfab": True, "polypizza": True, "polyhaven": True}


def asset(path: str) -> Path | None:
    """/demo/<slug>/thumb.webp -> the file, if it's one of the demo characters' thumbnails."""
    parts = path.strip("/").split("/")
    if len(parts) != 3 or parts[0] != "demo" or not parts[1].replace("_", "").replace("-", "").isalnum() \
            or parts[2] not in ("thumb.webp", "thumb.png"):
        return None
    for base in (CHAR_DIR, EXTRA_DIR):
        f = base / parts[1] / parts[2] if base else None
        if f and f.exists():
            return f
    return None


def search(job: dict, log) -> dict:
    """The recorded search, whatever was asked (filtered by the licenses and sources picked)."""
    import pipeline
    rec = recording()
    if not rec:
        raise RuntimeError("Demo mode: demo/search.json is missing.")
    req = rec.get("request", {})
    log("DEMO MODE: showing a recorded search; no Claude call, no API keys, no cost.")
    log(f"  recorded {rec.get('recorded', '')} for: “{req.get('description', '')}” "
        f"(subject: {req.get('subject') or 'any'})")
    if job.get("description") or job.get("images"):
        log("  your style description and references are not used in demo mode")
    time.sleep(0.6)
    summary = copy.deepcopy(rec["summary"])
    licenses = set(job.get("licenses") or []) or {"cc0", "by", "free-st"}
    srcs = set(job.get("sources") or []) or {"sketchfab", "polypizza", "polyhaven"}
    bundled = characters()
    results = []
    for c in summary["results"]:
        if c["license"] not in licenses or c["source"] not in srcs:
            continue
        ch = bundled.get(c["uid"])
        c["demo_character"] = bool(ch)
        if ch and ch.get("thumb"):
            c["thumb"] = c["thumb_small"] = f"/demo/{ch['slug']}/{ch['thumb']}"
        results.append(c)
    summary["results"] = results
    summary["ip_flagged"] = sum(bool(c.get("ip_risk")) for c in results)
    log(f"Searching… {summary.get('pool_size', len(results))} models with an allowed license (recorded)")
    time.sleep(0.6)
    log(f"Scoring… {len(results)} recorded scores (Claude's, from the live run)")
    time.sleep(0.4)
    # Register it like a live search, so Good/Bad verdicts can be saved.
    pool = {"id": uuid.uuid4().hex[:10], "brief": summary["brief"], "images": [], "subject": req.get("subject", ""),
            "cands": results, "counts": summary.get("pool_counts", {}), "tried": {c["uid"] for c in results},
            "scored": {c["uid"]: c for c in results}, "description": req.get("description", "")}
    pipeline.POOLS[pool["id"]] = pool
    summary["pool_id"] = pool["id"]
    summary["remaining"] = 0
    summary["demo"] = True
    n_demo = sum(c["demo_character"] for c in results)
    log(f"Done: {len(results)} models ({n_demo} bundled demo characters you can animate).")
    return summary


def more(job: dict, log) -> dict:
    raise RuntimeError("Demo mode: “Score more” needs Claude. Start StyleMatch Lite without --demo to use it.")
