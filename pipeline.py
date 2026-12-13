"""Style -> free 3D model search pipeline.

1. analyze_style: Claude turns a description and/or reference images into a style
   brief, keyword queries, and which sources suit the style.
2. search: runs every query on every chosen source (see sources.py), keeping only
   free, commercial-use licenses.
3. score_candidates: Claude looks at the thumbnails next to the references and
   scores style match 0-10, flagging anything that looks like third-party IP.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

import anthropic

import sources

MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = (
    "You are an art-direction assistant for game prototyping. You judge 3D art styles "
    "precisely and answer only with the requested JSON."
)

# Backend: "cli" runs the local `claude` command (uses your Claude Code login, no API key);
# "api" calls the Anthropic API with ANTHROPIC_API_KEY. Default: api if a key is set, else cli.
BACKEND = os.environ.get("STYLEMATCH_BACKEND") or ("api" if os.environ.get("ANTHROPIC_API_KEY") else "cli")
CLI_MODEL = os.environ.get("STYLEMATCH_MODEL")  # e.g. "opus" or "sonnet"; unset = your Claude Code default

_client: anthropic.Anthropic | None = None


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


def _claude_bin() -> str:
    path = shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
    if not os.path.exists(path):
        raise RuntimeError("The `claude` command was not found. Install Claude Code or set ANTHROPIC_API_KEY.")
    return path


def claude_json_cli(content: list, schema: dict, effort: str = "medium") -> dict:
    # The CLI takes the same content blocks over stream-json; it has no prompt caching control.
    blocks = [{k: v for k, v in b.items() if k != "cache_control"} for b in content]
    msg = {"type": "user", "message": {"role": "user", "content": blocks}}
    cmd = [
        _claude_bin(), "-p",
        "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
        "--no-session-persistence", "--tools", "", "--strict-mcp-config",
        "--system-prompt", SYSTEM_PROMPT, "--effort", effort,
        "--json-schema", json.dumps(schema),
    ]
    if CLI_MODEL:
        cmd += ["--model", CLI_MODEL]
    proc = subprocess.run(cmd, input=json.dumps(msg) + "\n", capture_output=True, text=True, timeout=600)
    result = None
    for line in proc.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "result":
            result = event
    if result is None:
        raise RuntimeError(f"claude CLI failed (exit {proc.returncode}): {(proc.stderr or proc.stdout)[-500:]}")
    if result.get("is_error") or result.get("structured_output") is None:
        raise RuntimeError(f"claude CLI error: {str(result.get('result'))[:500]}")
    return result["structured_output"]


def claude_json(content: list, schema: dict, max_tokens: int = 16000, effort: str = "medium") -> dict:
    if BACKEND == "cli":
        return claude_json_cli(content, schema, effort)
    resp = client().beta.messages.create(
        model=MODEL,
        max_tokens=max_tokens,
        system=SYSTEM_PROMPT,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": content}],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request.")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("Claude's answer was cut off (max_tokens).")
    text = next(b.text for b in resp.content if b.type == "text")
    return json.loads(text)


def _sniff_media_type(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:3] == b"GIF":
        return "image/gif"
    return "image/jpeg"


def _image_block(data_url_or_bytes) -> dict:
    if isinstance(data_url_or_bytes, str):
        header, b64 = data_url_or_bytes.split(",", 1)
        media_type = header.split(";")[0].removeprefix("data:") or "image/jpeg"
    else:
        media_type = _sniff_media_type(data_url_or_bytes)
        b64 = base64.standard_b64encode(data_url_or_bytes).decode()
    return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}}


# ---------------------------------------------------------------- 1. analyze

def brief_schema(enabled: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "style_name": {"type": "string"},
            "style_summary": {"type": "string"},
            "traits": {"type": "array", "items": {"type": "string"}},
            "avoid": {"type": "array", "items": {"type": "string"}},
            "queries": {"type": "array", "items": {"type": "string"}},
            "sources": {"type": "array", "items": {"type": "string", "enum": enabled}},
            "is_character": {"type": "boolean"},
        },
        "required": ["style_name", "style_summary", "traits", "avoid", "queries", "sources", "is_character"],
        "additionalProperties": False,
    }


def analyze_style(description: str, subject: str, images: list[str], enabled: list[str]) -> dict:
    source_lines = "\n".join(f"- {s}: {sources.SOURCE_INFO[s]['about']}" for s in enabled)
    content: list = [_image_block(img) for img in images]
    content.append({
        "type": "text",
        "text": f"""You are helping a game prototyping team find free 3D models that match a target art style.

{"The images above are style references." if images else "There are no reference images."}
Style description from the artist: {description.strip() or "(none - infer it from the references)"}
Subject / asset types wanted: {subject.strip() or "(any - the style is what matters)"}

Produce:
- style_name: a short name for the style (3-6 words).
- style_summary: 2-3 sentences describing the visual style precisely: shading model, palette, texture treatment, level of detail / polycount feel, proportions and shape language, outlines, lighting.
- traits: 5-10 short, concrete visual traits a reviewer could check on a thumbnail.
- avoid: 3-6 visual traits that would make a model a poor match.
- queries: 8-12 search queries. The libraries use plain keyword matching on titles and tags, so each query must be 1-4 words, using the vocabulary uploaders actually use (e.g. "low poly", "stylized", "hand painted", "toon", "cel shaded", "voxel", "cartoon", "pbr", "game ready", "mobile"). If a subject is given, most queries should combine subject + style words, with a few variations on the subject; also include 1-2 style-only queries. Do not include license words. Never put names of games, franchises, films, publishers or characters in the queries (e.g. Zelda, Pokemon, Mario, Fortnite), even if the artist names one: those searches return fan art of someone else's IP, which can't ship in a commercial game. Translate such a reference into the generic visual words that describe its look (e.g. "cel shaded", "painterly", "toon", "chibi").
- sources: which of these libraries are worth searching for this style (pick every one that could plausibly contain matches; drop only clear mismatches):
{source_lines}
- is_character: true if the team is looking for characters or creatures that would need animating (people, humanoids, heroes, NPCs, enemies, animals, monsters); false for props, environments, vehicles or anything inanimate.""",
    })
    return claude_json(content, brief_schema(enabled))


# ---------------------------------------------------------------- 2. search

def search_all(queries: list[str], chosen: list[str], licenses: list[str], max_faces: int | None,
               pages: int = 1, log=print) -> list[dict]:
    jobs = [(s, q) for s in chosen for q in queries]
    found: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(sources.SOURCE_INFO[s]["search"], q, licenses, max_faces, pages): (s, q) for s, q in jobs}
        failures: dict[str, int] = {}
        for fut, (s, q) in futures.items():
            try:
                results = fut.result()
            except Exception as e:  # one failed query shouldn't kill the run
                failures[s] = failures.get(s, 0) + 1
                if failures[s] <= 2:
                    log(f"  {sources.SOURCE_INFO[s]['label']} search failed for '{q}': {e}")
                continue
            for c in results:
                existing = found.setdefault(c["uid"], c)
                if q not in existing["queries"]:
                    existing["queries"].append(q)
    return list(found.values())


def shortlist(candidates: list[dict], n: int) -> list[dict]:
    """Rank within each source (query hits, then popularity), then interleave sources
    so one big library can't crowd the others out before visual scoring."""
    per_source: dict[str, list[dict]] = {}
    for c in candidates:
        if c["thumb_small"]:
            per_source.setdefault(c["source"], []).append(c)
    for lst in per_source.values():
        lst.sort(key=lambda c: (len(c["queries"]), c["popularity"]), reverse=True)
    out: list[dict] = []
    while len(out) < n and any(per_source.values()):
        for lst in per_source.values():
            if lst and len(out) < n:
                out.append(lst.pop(0))
    return out


# ---------------------------------------------------------------- 3. score

SCORE_SCHEMA = {
    "type": "object",
    "properties": {
        "scores": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "score": {"type": "integer"},
                    "reason": {"type": "string"},
                    "ip_risk": {"type": "boolean"},
                    "riggable": {"type": "boolean"},
                    "rig_kind": {"type": "string", "enum": ["humanoid", "quadruped", "other_creature", "none"]},
                },
                "required": ["index", "score", "reason", "ip_risk", "riggable", "rig_kind"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["scores"],
    "additionalProperties": False,
}


def _fetch(url: str) -> bytes | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": sources.USER_AGENT})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read()
    except Exception:
        return None


def _score_batch(prefix: list, batch: list[tuple[int, dict, bytes]], subject: str) -> list[dict]:
    content = list(prefix)
    for idx, cand, img in batch:
        content.append({"type": "text", "text": f"Candidate {idx}: \"{cand['name']}\" ({cand['faces'] or '?'} faces)"})
        content.append(_image_block(img))
    subject_rule = (
        f"The team wants: {subject}. Subject relevance counts for up to 2 points; style is the rest."
        if subject.strip() else
        "Ignore subject matter entirely - judge style only."
    )
    content.append({"type": "text", "text": f"""Score every candidate above (by its index) from 0 to 10 for how well its ART STYLE matches the target.
{subject_rule}
10 = could sit next to the references in the same game with no restyling. 5 = same broad family but clearly different treatment. 0 = unrelated style.
Thumbnails vary in lighting and background; look past that to shading, palette, texture treatment, shape language and detail level. Untextured/clay renders or scenes where the asset can't be judged should score low.
reason: one short sentence naming what matches or what doesn't.
ip_risk: true if the model appears to depict a recognisable copyrighted/trademarked character, brand, logo or game asset (fan art). Such models are unsafe for a commercial release regardless of the uploader's license.
riggable: true only if the thumbnail shows ONE humanoid character (head, two arms, two legs) standing in a T-pose, A-pose or neutral pose that an automatic humanoid rigger could handle. False for scenes, multi-character packs, quadrupeds, creatures without a humanoid body, busts and objects.
rig_kind: what the model is, if it's a single figure that could be animated: humanoid (two legs, two arms), quadruped (four-legged animal), other_creature (bird, snake, fish, insect, spider, monster without a humanoid body), or none (objects, scenes, multi-character packs, busts)."""})
    data = claude_json(content, SCORE_SCHEMA, max_tokens=8000)
    return data["scores"]


def fetch_thumbs(cands: list[dict]) -> list[tuple[int, dict, bytes]]:
    with ThreadPoolExecutor(max_workers=8) as pool:
        thumbs = list(pool.map(lambda c: _fetch(c["thumb_small"]), cands))
    return [(i, c, t) for i, (c, t) in enumerate(zip(cands, thumbs)) if t]


def score_candidates(cands: list[dict], brief: dict, images: list[str], subject: str,
                     batch_size: int = 12, log=print, stats: dict | None = None) -> list[dict]:
    """stats (optional) gets "no_thumbnail" and "unscored": candidates left out of the results, and why."""
    stats = stats if stats is not None else {}
    usable = fetch_thumbs(cands)
    stats["no_thumbnail"] = len(cands) - len(usable)
    stats.setdefault("unscored", 0)
    log(f"  downloaded {len(usable)}/{len(cands)} thumbnails")
    return _score_with_claude(usable, brief, images, subject, batch_size, log, stats)


def _small_ref(data_url: str, side: int = 512) -> bytes:
    """A reference image at thumbnail size: every scoring batch carries the references, and the thumbnails
    they're compared with are ~512 px, so a bigger reference only costs time and tokens."""
    import io
    from PIL import Image
    im = Image.open(io.BytesIO(base64.standard_b64decode(data_url.split(",", 1)[1]))).convert("RGB")
    im.thumbnail((side, side))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def _score_with_claude(usable, brief: dict, images: list[str], subject: str, batch_size: int, log,
                       stats: dict | None = None) -> list[dict]:
    prefix: list = []
    if images:
        prefix.append({"type": "text", "text": "STYLE REFERENCES:"})
        prefix.extend(_image_block(_small_ref(img)) for img in images)
    prefix.append({
        "type": "text",
        "text": "TARGET STYLE: " + brief["style_name"] + "\n" + brief["style_summary"]
                + "\nTraits: " + "; ".join(brief["traits"])
                + "\nPoor match if: " + "; ".join(brief["avoid"])
                + "\n\nCANDIDATES:",
        # Same prefix for every batch -> cache it (API backend only).
        "cache_control": {"type": "ephemeral"},
    })

    batches = [usable[i:i + batch_size] for i in range(0, len(usable), batch_size)]
    by_index: dict[int, dict] = {}
    failed: list = []
    done = 0
    # All batches at once: each is one Claude call, and they don't depend on each other.
    with ThreadPoolExecutor(max_workers=max(1, min(len(batches), 16))) as pool:
        futs = [(b, pool.submit(_score_batch, prefix, b, subject)) for b in batches]
        for b, fut in futs:
            try:
                for s in fut.result():
                    by_index[s["index"]] = s
            except Exception as e:
                log(f"  a scoring batch failed ({e}); it will be tried again")
                failed.append(b)
            done += 1
            log(f"  scored batch {done}/{len(batches)}")
    # One more try for batches that failed (timeouts, a dropped connection), one at a time.
    for b in failed:
        try:
            for s in _score_batch(prefix, b, subject):
                by_index[s["index"]] = s
            log("  retried a failed batch ✓")
        except Exception as e:
            log(f"  a scoring batch failed twice ({e}); {len(b)} models are left out")
    if stats is not None:
        stats["unscored"] = stats.get("unscored", 0) + sum(1 for i, _, _ in usable if i not in by_index)

    out = []
    for i, c, _ in usable:
        s = by_index.get(i)
        if not s:
            continue
        out.append({**c, "score": max(0, min(10, s["score"])), "reason": s["reason"], "ip_risk": s["ip_risk"],
                    "riggable": s["riggable"], "rig_kind": s.get("rig_kind", "none")})
    out.sort(key=lambda c: (not c["ip_risk"], c["score"], c["popularity"]), reverse=True)
    return out


# ---------------------------------------------------------------- run

ALLOWED_LICENSES = {"cc0", "by", "free-st"}
ANIMATABLE_SOURCES = {"polypizza", "sketchfab"}  # sources we can download a model file from


# Each search keeps its whole list of found models, so "score more" can go on down the same list without a new
# brief or search. In memory; the last POOLS_KEEP searches only.
POOLS: dict[str, dict] = {}
POOLS_KEEP = 10


def _mark_animatable(results: list[dict], brief: dict) -> None:
    """The humanoid rigger needs a character search, a single humanoid (both checks agree) and a model file
    it can download."""
    for c in results:
        c["animatable"] = bool(brief["is_character"] and c["riggable"] and c["rig_kind"] == "humanoid"
                               and c["source"] in ANIMATABLE_SOURCES)


def _remaining(pool: dict) -> int:
    """Models of the search that "score more" can still score: with a thumbnail, not tried yet."""
    return sum(1 for c in pool["cands"] if c["thumb_small"] and c["uid"] not in pool["tried"])


def _summary(pool: dict, results: list[dict], short_n: int, stats: dict) -> dict:
    return {"brief": pool["brief"], "results": results, "pool_size": len(pool["cands"]),
            "pool_counts": pool["counts"], "shortlisted": short_n, "no_thumbnail": stats.get("no_thumbnail", 0),
            "unscored": stats.get("unscored", 0), "pool_id": pool["id"],
            "remaining": _remaining(pool), "ip_flagged": sum(c["ip_risk"] for c in results)}


def run(job: dict, log) -> dict:
    description, subject, images = job["description"], job["subject"], job["images"]
    licenses = [l for l in job["licenses"] if l in ALLOWED_LICENSES] or sorted(ALLOWED_LICENSES)
    available = sources.available_sources()
    enabled = [s for s in job.get("sources") or list(sources.SOURCE_INFO) if available.get(s)]
    if not enabled:
        raise RuntimeError("No usable sources selected (Poly Pizza needs POLYPIZZA_API_KEY).")

    t0 = time.time()
    log("Analyzing the style with Claude…")
    brief = analyze_style(description, subject, images, enabled)
    t_brief = time.time()
    chosen = [s for s in enabled if s in brief["sources"]] or enabled
    log(f"  style: {brief['style_name']}")
    log(f"  {len(brief['queries'])} queries: " + ", ".join(brief["queries"]))
    skipped = [sources.SOURCE_INFO[s]["label"] for s in enabled if s not in chosen]
    log("  sources: " + ", ".join(sources.SOURCE_INFO[s]["label"] for s in chosen)
        + (f" (skipped as a poor style fit: {', '.join(skipped)})" if skipped else ""))

    log(f"Searching ({', '.join(licenses)} licenses only)…")
    cands = search_all(brief["queries"], chosen, licenses, job.get("max_faces"), job.get("pages", 1), log)
    counts = {}
    for c in cands:
        counts[c["source_label"]] = counts.get(c["source_label"], 0) + 1
    log(f"  {len(cands)} unique models with an allowed license: "
        + ", ".join(f"{k} {v}" for k, v in counts.items()))
    t_search = time.time()
    short = shortlist(cands, job.get("max_candidates", 72))
    log(f"Scoring the top {len(short)} thumbnails against the style…")
    stats: dict = {}
    results = score_candidates(short, brief, images, subject, log=log, stats=stats)
    _mark_animatable(results, brief)
    if brief["is_character"]:
        log(f"  character search: {sum(c['animatable'] for c in results)} humanoids that can be rigged")
    brief["sources_searched"] = [sources.SOURCE_INFO[s]["label"] for s in chosen]
    pool = {"id": uuid.uuid4().hex[:10], "brief": brief, "images": images, "subject": subject, "cands": cands,
            "counts": counts, "tried": {c["uid"] for c in short}, "scored": {c["uid"]: c for c in results},
            "description": description}
    POOLS[pool["id"]] = pool
    while len(POOLS) > POOLS_KEEP:
        POOLS.pop(next(iter(POOLS)))
    out = _summary(pool, results, len(short), stats)
    if out["ip_flagged"]:
        log(f"  {out['ip_flagged']} flagged as possible fan art of someone else's IP (hidden by default)")
    left_out = stats.get("no_thumbnail", 0) + stats.get("unscored", 0)
    if left_out:
        log(f"  {left_out} of the {len(short)} shortlisted models aren't in the results "
            f"({stats.get('no_thumbnail', 0)} without a thumbnail, {stats.get('unscored', 0)} not scored)")
    now = time.time()
    log(f"Done: {len(results)} models scored in {now - t0:.0f} s (style brief {t_brief - t0:.0f} s, "
        f"search {t_search - t_brief:.0f} s, scoring {now - t_search:.0f} s).")
    return out


def more(job: dict, log) -> dict:
    """Score the next models of an earlier search's list (no new brief or search). Returns only the new results."""
    pool = POOLS.get(job["pool_id"])
    if not pool:
        raise RuntimeError("This search is no longer in memory (the server restarted, or it's an old one). "
                           "Run the search again.")
    n = max(1, min(150, int(job.get("n", 72))))
    order = shortlist(pool["cands"], len(pool["cands"]))
    nxt = [c for c in order if c["uid"] not in pool["tried"]][:n]
    if not nxt:
        raise RuntimeError("Every model this search found has been scored.")
    pool["tried"] |= {c["uid"] for c in nxt}
    t0 = time.time()
    log(f"Scoring {len(nxt)} more from the same search ({_remaining(pool)} left after these)…")
    stats: dict = {}
    results = score_candidates(nxt, pool["brief"], pool["images"], pool["subject"], log=log, stats=stats)
    _mark_animatable(results, pool["brief"])
    pool["scored"].update({c["uid"]: c for c in results})
    log(f"Done: {len(results)} more models scored in {time.time() - t0:.0f} s.")
    return _summary(pool, results, len(nxt), stats)


# ---------------------------------------------------------------- judgments (to measure scoring accuracy)

JUDGMENTS = sources.DATA_DIR / "judgments"
_judge_lock = __import__("threading").Lock()  # clicks arrive together: one read-modify-write at a time


def judge(pool_id: str, uid: str, verdict: str | None) -> dict:
    """Save the user's verdict on one result ("good" | "bad" | None to clear) with everything needed to score
    that search again later: judgments/<pool_id>.json (brief, subject, description, candidates) and the
    reference images beside it. tests/score_eval.py measures how well the scoring agrees with these."""
    pool = POOLS.get(pool_id)
    if not pool or uid not in pool["scored"]:
        raise KeyError("unknown search or model")
    with _judge_lock:
        return _judge(pool, pool_id, uid, verdict)


def _judge(pool: dict, pool_id: str, uid: str, verdict: str | None) -> dict:
    JUDGMENTS.mkdir(exist_ok=True)
    path = JUDGMENTS / f"{pool_id}.json"
    data = json.loads(path.read_text()) if path.exists() else None
    if data is None:
        refs = []
        for i, img in enumerate(pool["images"]):
            ref = JUDGMENTS / f"{pool_id}_ref{i}.jpg"
            ref.write_bytes(base64.standard_b64decode(img.split(",", 1)[1]))
            refs.append(ref.name)
        data = {"created": time.strftime("%Y-%m-%d %H:%M"), "description": pool.get("description", ""),
                "subject": pool["subject"], "brief": pool["brief"], "refs": refs, "items": {}}
    c = pool["scored"][uid]
    if verdict in ("good", "bad"):
        data["items"][uid] = {k: c.get(k) for k in ("name", "source", "url", "thumb_small", "faces", "score", "reason",
                                                    "ip_risk")} | {"verdict": verdict}
    else:
        data["items"].pop(uid, None)
    path.write_text(json.dumps(data, indent=1))
    return {"ok": True, "judged": len(data["items"])}
