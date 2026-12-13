"""Rig and animate a chosen model in Blender (free, offline, no third-party service).

Flow (run): download -> prepare in Blender (clean up, 1.8 m tall, facing front; Claude checks which way is up
and which side is the front) -> Claude places 15 joint markers on the front render (rigmarkers.py) -> Claude
marks the finger joints on close-ups of the hand -> Blender builds a Rigify-based game skeleton on those
joints and skins the mesh (blender/rig_blender.py) -> the hand-made library clips are retargeted onto it
(blender/clips.py) -> one GLB with every clip.

Also: the marker editor (manual markers, "Fix rig", turn 180°), the finger editor ("Fix fingers"), changing
the clips of a finished job (reuses its rig), and a per-model rig cache. In demo mode (demo.py) the bundled
characters use recorded orientation, markers and finger marks, so no Claude call is made.
"""

from __future__ import annotations

import json
import shutil
import time
import uuid
from pathlib import Path

import assets
import demo
import rigmarkers
from modelcheck import ROLL_FOR_HEAD, VIEW_NAMES, YAW_FOR_VIEW, RigError, check_orientation


def _load_json(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return default


def _save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1))


# ---------------------------------------------------------------- clip library

# Clips from the animation library (assets/animations, Quaternius' CC0 Universal Animation Library),
# retargeted onto each character. The one clip table is assets/animations/clips.json (also read by
# blender/clips.py and served to the page); "wave" isn't in the free pack and stays procedural.
CLIP_TABLE = _load_json(assets.ROOT / "assets" / "animations" / "clips.json", {}) or {}
CLIPS = [c["id"] for c in CLIP_TABLE.get("clips", [])]
DEFAULT_CLIPS = [c for c in CLIP_TABLE.get("default", []) if c in CLIPS] or CLIPS[:1]
ANIM_LIBRARY = assets.ROOT / "assets" / "animations" / CLIP_TABLE.get("library", "UAL1_Standard.glb")


def clip_menu() -> dict:
    """The clip list for the Animate dialog: ids grouped as in clips.json, and the default picks."""
    return {"clips": [{"id": c["id"], "group": c.get("group", "")} for c in CLIP_TABLE.get("clips", [])],
            "default": DEFAULT_CLIPS}


def _library_args() -> list[str]:
    return ["--library", str(ANIM_LIBRARY)] if ANIM_LIBRARY.exists() else []


# ---------------------------------------------------------------- markers

def _prep_from(rig: dict) -> dict:
    d = assets.WORK / rig["prep_dir"]
    meta = _load_json(d / "character.json", {})
    return {**meta, "fbx": d / "character.fbx", "preview_png": d / "front.png"}


def _needs_markers(work_id: str, rig: dict, message: str, mode: str = "continue") -> dict:
    """Result telling the page to open the marker editor, with the sanity check of the current markers
    (rigmarkers.check), so doubtful ones show in red."""
    warnings = []
    if set(rigmarkers.POINTS) <= set(rig.get("markers_px") or {}):
        png = assets.WORK / rig["prep_dir"] / "front.png"
        warnings = rigmarkers.check(rig["markers_px"], png.read_bytes() if png.exists() else None)
    return {"needs_markers": True, "work_id": work_id, "mode": mode, "message": message,
            "preview_url": f"/work/{rig['prep_dir']}/front.png?v={int(time.time())}",
            "size_px": rig.get("size_px", 768), "markers": rig.get("markers_px") or {},
            "marker_keys": list(rigmarkers.POINTS), "warnings": warnings}


def _clean_markers(m: dict, size: int) -> dict:
    out = {}
    for k in rigmarkers.POINTS:
        v = (m or {}).get(k)
        if not isinstance(v, dict):
            raise RigError(f"Marker '{k}' is missing.")
        out[k] = {"x": max(1.0, min(size - 1.0, float(v["x"]))), "y": max(1.0, min(size - 1.0, float(v["y"])))}
    return out


def _write_markers(px: dict, prep: dict, job_dir: Path) -> Path:
    """Markers file for the rig scripts (fit_joints.load_markers); each rig attempt gets its own numbered file."""
    n = len(list(job_dir.glob("rig_markers_*.json"))) + 1
    path = job_dir / f"rig_markers_{n}.json"
    _save_json(path, {"pixels": px, "world_cm": rigmarkers.markers_to_world(px, prep)})
    return path


# ---------------------------------------------------------------- download + prepare

def _download_and_prepare(cand: dict, job_dir: Path, log, model: Path | None = None) -> tuple[Path, dict, int]:
    """Download (unless `model` is given), clean up in Blender, stand it upright and turn it to face front.
    Returns (model, prep, yaw applied)."""
    if model is None:
        log(f"Downloading “{cand['name']}” from {cand['source_label']}…")
        model = assets.fetch_model(cand, job_dir)
    log("Preparing the model in Blender (clean up, scale, face front)…")
    prep = assets.prepare(model, job_dir)
    check = check_orientation(prep)
    roll = ROLL_FOR_HEAD.get(check["head"], 0)
    if roll:   # lying on its side or upside down: stand it up, then look again
        log(f"  model was lying with its head at image-{check['head']}; standing it up")
        prep = assets.prepare(model, job_dir, roll=roll)
        check = check_orientation(prep)
        if check["head"] != "top":
            raise RigError("Couldn't stand this model upright automatically "
                           f"(its head still points {check['head']} after turning it).")
    if check["front_by"] == "unclear":
        log("  couldn't tell its front from its back; keeping the file's orientation")
    turn = YAW_FOR_VIEW.get(check["front_view"], 0)
    if turn:
        how = "its feet" if check["front_by"] == "toes" else "its face and body"
        log(f"  its front was on the {VIEW_NAMES[check['front_view']]} side (judged by {how}); turning it {turn}°")
        prep = assets.prepare(model, job_dir, extra_yaw=turn, roll=roll)
    if not check["humanoid"]:
        raise RigError(f"This doesn't look like a single humanoid, so it can't be rigged. {check['problem']}".strip())
    if check["problem"]:
        log(f"  note: {check['problem']}")
    return model, prep, turn


def own_rig(model: Path) -> dict:
    """Does the downloaded file already have a skinned skeleton (and animations)? Read from the glTF itself."""
    import struct
    try:
        if model.suffix.lower() == ".glb":
            b = model.read_bytes()
            n = struct.unpack("<I", b[12:16])[0]
            gltf = json.loads(b[20:20 + n])
        elif model.suffix.lower() == ".gltf":
            gltf = json.loads(model.read_text())
        else:
            return {}
    except (OSError, ValueError, struct.error):
        return {}
    if not gltf.get("skins"):
        return {}
    return {"bones": max(len(sk.get("joints", [])) for sk in gltf["skins"]),
            "animations": [a.get("name", "") for a in gltf.get("animations", [])]}


# ---------------------------------------------------------------- fingers

def finger_plan(job_dir: Path, fbx: Path, markers: Path, log, recorded: dict | None = None) -> tuple[str, Path | None]:
    """How to rig the fingers: ("points", fingers file) when finger joints were marked on close-ups of the hand,
    ("none", None) for a hand without separate fingers (a mitten, a block) or when they couldn't be marked.
    The marks come from Claude, or from `recorded` (demo mode: marks saved from an earlier run, no Claude).
    They are kept in job_dir/fingers.json, so Fix rig, Fix fingers and the rig cache don't ask again."""
    path = job_dir / "fingers.json"
    data = _load_json(path)
    if data is None:
        log("Placing finger joints (" + ("recorded marks, demo mode" if recorded else "Claude") + ", close-ups of the hand)…")
        try:
            png = job_dir / "hand.png"
            assets.blender("hand_view.py", str(fbx), str(markers), str(png))
            view = _load_json(png.with_suffix(".json"))
            if recorded:
                found = ({"fingers": recorded["px"]["fingers"], "thumb": tuple(recorded["px"]["thumb"]),
                          "issues": recorded.get("issues", [])} if recorded.get("kind") == "points" else None)
                last = {"hand": recorded.get("hand"), "problem": recorded.get("problem", "")}
            else:
                found = rigmarkers.locate_fingers_checked(png.read_bytes(), Path(view["front_png"]).read_bytes(), view, log)
                last = getattr(rigmarkers.locate_fingers, "last", {}) or {}
        except Exception as e:  # Blender or Claude failed: rig without finger bones (the hand moves in one piece)
            log(f"  couldn't mark the fingers ({str(e).splitlines()[-1][:120] if str(e) else 'error'}); "
                "the hands are rigged without finger bones")
            return "none", None
        data = ({"kind": "points", "points": rigmarkers.fingers_to_world(found, view), "count": len(found["fingers"]) + 1,
                 "px": {"fingers": found["fingers"], "thumb": list(found["thumb"])}, "view": view,
                 "issues": found.get("issues", [])}
                if found else {"kind": "none", "hand": last.get("hand"), "problem": last.get("problem", ""), "view": view})
        _save_json(path, data)
        log(f"  {data['count']} fingers marked" if found else
            f"  no separate fingers to rig ({data.get('hand') or 'unclear'}): the hand stays one piece")
    if data.get("kind") == "points":
        pts = job_dir / "finger_points.json"
        _save_json(pts, data["points"])
        return "points", pts
    return "none", None


def finger_names(n: int) -> list[str]:
    return rigmarkers.FINGER_NAMES.get(n, rigmarkers.FINGER_NAMES[4])


# ---------------------------------------------------------------- rig + clips

def blender_rig(fbx: Path, markers: Path, out_glb: Path, log, fingers: tuple[str, Path | None] = ("none", None)) -> dict:
    """Rig with the Rigify-based skeleton (blender/rig_blender.py). With finger points, finger bones are added on
    them; if that fails, the model is rigged again without finger bones. Whether the fingers are good enough to
    animate is decided in clips.py."""
    mode, pts = fingers
    attempts = ([["--finger-points", str(pts)]] if mode == "points" and pts else []) + [[]]
    log("Rigging with Blender (Rigify skeleton)…")
    reason = "error"
    for extra in attempts:
        try:
            assets.blender("rig_blender.py", str(fbx), str(markers), str(out_glb), *extra)
            report = _load_json(out_glb.with_suffix(".json"), {}) or {}
            report.setdefault("rigger", "rigify")
            placed = sum(1 for v in (report.get("fingers") or {}).values() if v == "placed")
            log("  rigged ✓" + (f" (with {placed} finger chains per hand)" if placed else ""))
            if "fused" in (report.get("fingers") or {}).values():
                log("  the marked fingers are one solid piece (carved or painted on, no gaps between them): "
                    "rigged without finger bones")
            return report
        except RuntimeError as e:
            reason = str(e).splitlines()[-1] if str(e) else "error"
            if extra:
                log(f"  rigging with finger bones failed ({reason}); rigging without them…")
    raise RuntimeError(f"Blender couldn't rig this model: {reason}")


def _animate(job_dir: Path, wanted: list[str], log) -> Path:
    """Retarget the library clips onto job_dir/skinned.glb -> job_dir/animated.glb."""
    args = _library_args()
    if (job_dir / "held.json").exists():
        args += ["--held", str(job_dir / "held.json")]
    if ((_load_json(job_dir / "request.json") or {}).get("fingers")) == "off":
        args += ["--no-fingers"]
    log(f"Animating: {', '.join(wanted)} (hand-made animation library, retargeted)…")
    if not ANIM_LIBRARY.exists():
        log("  animation library not found (assets/animations); using the simple built-in clips")
    out = job_dir / "animated.glb"
    assets.blender("clips.py", str(job_dir / "skinned.glb"), str(out), "--clips", ",".join(wanted), *args)
    return out


def _rig_and_animate(work_id: str, rig: dict, wanted: list[str], log) -> dict:
    """Rig the prepared model from rig["markers_px"], add the clips, write the GLB. No Claude calls, except the
    first finger marks of a model (finger_plan)."""
    job_dir = assets.WORK / work_id
    prep = _prep_from(rig)
    markers = _write_markers(rig["markers_px"], prep, job_dir)
    held = rigmarkers.held_to_world(rig.get("held_px"), prep["preview"])
    if held:
        _save_json(job_dir / "held.json", held)
    else:
        (job_dir / "held.json").unlink(missing_ok=True)
    fingers = finger_plan(job_dir, prep["fbx"], markers, log, recorded=rig.get("fingers_recorded"))
    report = blender_rig(prep["fbx"], markers, job_dir / "skinned.glb", log, fingers)
    rig["rigger"] = report.get("rigger")
    _save_json(job_dir / "rig.json", rig)
    out = _animate(job_dir, wanted, log)
    cand = (_load_json(job_dir / "request.json") or {}).get("candidate")
    if cand and cand.get("uid"):
        _remember_rig(cand, work_id, rig)
    return _finish(work_id, job_dir, out, report, rig.get("extra_yaw", 0), log)


def _finish(work_id: str, job_dir: Path, out: Path, rig: dict, turn: int, log) -> dict:
    """`rig` is the rig script's report ({"rigger": "rigify" | "own", ...})."""
    report = _load_json(out.with_suffix(".json"), {}) or {}
    clips = [{"name": n} for n in report.get("clips", [])]
    _save_json(job_dir / "job.json", {"rigger": rig.get("rigger"), "extra_yaw": turn,
                                      "rig": rig, "clips": clips, "sources": report.get("source", {})})
    own = sum(1 for v in (report.get("source") or {}).values() if v == "own")
    fingers = report.get("fingers") or ""
    if fingers and fingers != "no finger bones":
        log("  fingers animated" if fingers.startswith("on") else f"  fingers not animated ({fingers.split(': ', 1)[-1]})")
    log(f"Done: {len(clips)} animations" + (f" ({own} the model's own)" if own else "")
        + ", no third-party service used.")
    req = _load_json(job_dir / "request.json") or {}
    return {"work_id": work_id, "rigger": rig.get("rigger"),
            "glb_url": f"/work/{work_id}/animated.glb?v={int(time.time())}",
            "clips": clips, "can_fix_rig": rig.get("rigger") != "own",
            "clip_ids": [c for c in req.get("clips") or [] if c in CLIPS],
            "fingers": report.get("fingers"), "fingers_choice": req.get("fingers", "auto"),
            "finger_marks": bool((_load_json(job_dir / "fingers.json") or {}).get("view")) and (job_dir / "rig.json").exists()}


# ---- per-model rig cache: animating the same model again reuses its rig (no download, no Claude, same skeleton)
RIG_CACHE = assets.WORK / "blender_rigs.json"
# Bump when prepare.py, fit_joints.py, rig_blender.py or rigmarkers.py change the rigs they make: older cached
# rigs are then made again.
RIG_VERSION = 2   # 2: hands whose fingers are one solid piece get no finger bones


def _remember_rig(cand: dict, work_id: str, rig: dict) -> None:
    data = _load_json(RIG_CACHE, {}) or {}
    data[cand["uid"]] = {"work_id": work_id, "version": RIG_VERSION, "rigger": rig.get("rigger")}
    _save_json(RIG_CACHE, data)


def _reuse_rig(cand: dict, work_id: str, log) -> dict | None:
    """Copy the latest working rig of this model into the new job; returns its rig info, or None."""
    entry = (_load_json(RIG_CACHE, {}) or {}).get(cand.get("uid") or "")
    if not entry or entry.get("version") != RIG_VERSION:
        return None
    src = assets.WORK / str(entry.get("work_id", ""))
    rig = _load_json(src / "rig.json")
    if not rig or not all((src / f).exists() for f in ("skinned.glb", "character.fbx", "character.json", "front.png")):
        return None
    job_dir = assets.WORK / work_id
    shutil.copytree(src, job_dir, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("animated.*", "job.json", "request.json"))
    rig = {**rig, "prep_dir": work_id, "model": str(Path(work_id, *Path(rig["model"]).parts[1:]))}
    _save_json(job_dir / "rig.json", rig)
    log(f"Reusing the rig from an earlier run of “{cand['name']}” (no download, no Claude).")
    return rig


# ---------------------------------------------------------------- jobs

def run(params: dict, log) -> dict:
    """Animate a search result: rig it (or reuse its cached rig) and add the chosen library clips."""
    cand = params["candidate"]
    work_id = uuid.uuid4().hex[:10]
    job_dir = assets.WORK / work_id
    job_dir.mkdir(parents=True, exist_ok=True)
    wanted = [c for c in params.get("clips") or DEFAULT_CLIPS if c in CLIPS] or DEFAULT_CLIPS
    _save_json(job_dir / "request.json", {"candidate": cand, "clips": wanted})
    out = job_dir / "animated.glb"

    rig = None if params.get("manual_markers") else _reuse_rig(cand, work_id, log)
    if rig:
        _animate(job_dir, wanted, log)
        report = _load_json(job_dir / "skinned.json", {}) or {}
        report.setdefault("rigger", rig.get("rigger"))
        return _finish(work_id, job_dir, out, report, rig.get("extra_yaw", 0), log)

    if demo.ON:
        return _run_demo(cand, work_id, job_dir, wanted, params, log)

    # A model that comes with its own rig: keep its skeleton, weights and animations (they were made for
    # it) and only add the library clips it lacks, retargeted onto its skeleton.
    log(f"Downloading “{cand['name']}” from {cand['source_label']}…")
    model = assets.fetch_model(cand, job_dir)
    own = own_rig(model)
    if own:
        n = len(own["animations"])
        log(f"This model has its own rig ({own['bones']} bones" + (f", {n} animations" if n else "")
            + "): keeping it and adding the missing clips…")
        try:
            assets.blender("clips.py", str(model), str(out), "--keep-own", "--clips", ",".join(wanted), *_library_args())
            return _finish(work_id, job_dir, out, {"rigger": "own"}, 0, log)
        except RuntimeError as e:
            reason = next((ln for ln in str(e).splitlines() if "CLIPS_FAILED" in ln), str(e).splitlines()[-1])
            log(f"  couldn't use its rig ({reason.replace('CLIPS_FAILED', '').strip()[:120]}); rigging it from scratch")

    _model, prep, turn = _download_and_prepare(cand, job_dir, log, model=model)
    rig = {"prep_dir": work_id, "size_px": prep["preview"]["size_px"], "extra_yaw": turn,
           "roll": prep.get("roll_applied_deg", 0.0), "model": str(model.relative_to(assets.WORK)), "markers_px": {}}
    _save_json(job_dir / "rig.json", rig)

    log("Placing joint markers (Claude)…")
    # No silent generic fallback: a rig built on guessed joints looks broken. If Claude can't place them,
    # hand the editor to the user with rough starting positions instead.
    try:
        rig["markers_px"], rig["held_px"] = rigmarkers.place(prep["preview_png"].read_bytes(), prep["preview"]["size_px"])
        if rig["held_px"]:
            log(f"  holds an object in the {rig['held_px']['hand']} hand: it will move rigidly with the hand"
                + ("" if rig["held_px"]["hand"] != "left" else " (the library's weapon clips use the right hand)"))
    except RigError as e:
        log(f"  {e}")
        rig["markers_px"] = rigmarkers.default_markers(prep)
        _save_json(job_dir / "rig.json", rig)
        return _needs_markers(work_id, rig, f"{e} Drag the markers onto the joints, then press "
                                            "“Rig with these markers”.")
    _save_json(job_dir / "rig.json", rig)
    if params.get("manual_markers"):
        return _needs_markers(work_id, rig, "Drag the markers onto the joints (or keep Claude's suggestion), "
                                            "then press “Rig with these markers”.")
    return _rig_and_animate(work_id, rig, wanted, log)


def _run_demo(cand: dict, work_id: str, job_dir: Path, wanted: list[str], params: dict, log) -> dict:
    """Demo mode: a bundled character with its recorded orientation, joint markers and finger marks.
    Only Blender runs; no download, no Claude."""
    ch = demo.character(cand.get("uid", ""))
    if not ch:
        raise RigError("Demo mode can only animate the bundled demo characters (marked “Demo character”). "
                       "Start StyleMatch Lite without --demo to animate any search result.")
    model = job_dir / "source" / ch["model"].name
    model.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ch["model"], model)
    log(f"Demo mode: using the {'local' if ch.get('extra') else 'bundled'} copy of “{cand['name']}” ({ch['license']}) "
        "and its recorded joint markers; no download, no Claude.")
    log("Preparing the model in Blender (clean up, scale, face front)…")
    prep = assets.prepare(model, job_dir, extra_yaw=ch["extra_yaw"], roll=ch["roll"])
    rig = {"prep_dir": work_id, "size_px": prep["preview"]["size_px"], "extra_yaw": ch["extra_yaw"],
           "roll": ch["roll"], "model": str(model.relative_to(assets.WORK)),
           "markers_px": ch["markers_px"], "held_px": ch.get("held_px"), "fingers_recorded": ch.get("fingers")}
    _save_json(job_dir / "rig.json", rig)
    if params.get("manual_markers"):
        return _needs_markers(work_id, rig, "Demo mode: these are the recorded markers. Drag them onto the joints "
                                            "(or keep them), then press “Rig with these markers”.")
    return _rig_and_animate(work_id, rig, wanted, log)


def rig_markers(params: dict) -> dict:
    """Current rig markers for a finished animation job (to open 'Fix rig')."""
    job_dir = assets.WORK / params["work_id"]
    rig = _load_json(job_dir / "rig.json")
    if not rig or not rig.get("prep_dir"):
        raise RigError("This animation has no editable rig (it kept the model's own rig).")
    return _needs_markers(params["work_id"], rig, "Adjust the markers, then press “Rig with these markers”. "
                                                  "Every clip is made again with the new rig.", mode="fix")


def manual(params: dict, log) -> dict:
    """Rig again from hand-placed markers ('rig': continue a job, or 'Fix rig' on a finished one), or turn the
    model 180° first ('flip') when front and back were mixed up."""
    work_id, action, mode = params["work_id"], params.get("action", "rig"), params.get("mode", "continue")
    job_dir = assets.WORK / work_id
    rig = _load_json(job_dir / "rig.json")
    req = _load_json(job_dir / "request.json", {})
    if not rig or not rig.get("prep_dir"):
        raise RigError("No rig information for this job.")
    if action == "flip":
        rig["extra_yaw"] = (rig.get("extra_yaw", 0) + 180) % 360
        for f in ("fingers.json", "finger_points.json"):   # the hands moved: mark the fingers again
            (job_dir / f).unlink(missing_ok=True)
        rig.pop("fingers_recorded", None)                  # recorded marks belong to the old orientation
        log("Turning the model 180° in Blender…")
        assets.prepare(assets.WORK / rig["model"], assets.WORK / rig["prep_dir"], extra_yaw=rig["extra_yaw"],
                       roll=rig.get("roll", 0.0))
        _save_json(job_dir / "rig.json", rig)
        log("Turned. Check the markers, then rig.")
        return _needs_markers(work_id, rig, "Turned the model 180°. Check the markers, then press "
                                            "“Rig with these markers”.", mode=mode)
    rig["markers_px"] = _clean_markers(params.get("markers") or {}, rig.get("size_px", 768))
    _save_json(job_dir / "rig.json", rig)
    if not params.get("confirm"):
        res = _needs_markers(work_id, rig, "", mode=mode)
        if res["warnings"]:
            log("Some markers look off; check them (in red) or rig anyway.")
            res["message"] = "Some markers look off (in red). Move them, or press “Rig anyway”."
            return res
    log("Rigging with your markers…")
    wanted = [c for c in req.get("clips") or [] if c in CLIPS] or DEFAULT_CLIPS
    return _rig_and_animate(work_id, rig, wanted, log)


def set_clips(params: dict, log) -> dict:
    """Change which library clips a finished job has (add or remove), reusing its rig: only the clips step runs
    again (a few seconds, no download, no Claude)."""
    work_id = params["work_id"]
    job_dir = assets.WORK / work_id
    job = _load_json(job_dir / "job.json") or {}
    wanted = [c for c in CLIPS if c in (params.get("clips") or [])]
    if not wanted:
        raise RigError("Pick at least one animation.")
    req = _load_json(job_dir / "request.json") or {}
    req["clips"] = wanted
    if params.get("fingers") in ("auto", "off"):
        req["fingers"] = params["fingers"]
    _save_json(job_dir / "request.json", req)
    if job.get("rigger") == "own":
        models = sorted((job_dir / "source").rglob("*.gl*"))
        if not models:
            raise RigError("The downloaded model of this job is gone; animate it again.")
        log(f"Animating: {', '.join(wanted)} (keeping the model's own rig and animations)…")
        out = job_dir / "animated.glb"
        assets.blender("clips.py", str(models[0]), str(out), "--keep-own", "--clips", ",".join(wanted), *_library_args())
        report = {"rigger": "own"}
    else:
        if not (job_dir / "skinned.glb").exists():
            raise RigError("This job has no rig to reuse; animate it again.")
        out = _animate(job_dir, wanted, log)
        report = _load_json(job_dir / "skinned.json", {}) or {}
        report.setdefault("rigger", job.get("rigger"))
    return _finish(work_id, job_dir, out, report, job.get("extra_yaw", 0), log)


# ---------------------------------------------------------------- fingers by hand (viewer: "Fix fingers")

def finger_marks(params: dict) -> dict:
    """The finger marks on the hand close-ups, for the finger editor."""
    work_id = params["work_id"]
    data = _load_json(assets.WORK / work_id / "fingers.json") or {}
    if not data.get("view"):
        raise RigError("This animation has no finger marks to edit; animate it again.")
    v = int(time.time())
    if data.get("kind") == "points":
        px = data["px"]
    else:   # no fingers were rigged: offer a starting hand to place (4 fingers + thumb)
        s = data["view"]["back"]["size_px"]
        wx, wy = data["view"]["back"]["wrist_px"]
        px = {"fingers": [[(wx + s * (0.12 + 0.12 * j), wy + s * (i - 1.5) * 0.08) for j in range(4)] for i in range(4)],
              "thumb": ["A", [(wx + s * (0.05 + 0.08 * j), wy + s * 0.22) for j in range(4)]]}
    return {"work_id": work_id, "size_px": data["view"]["back"]["size_px"], "fingers": px["fingers"],
            "thumb_view": px["thumb"][0], "thumb": px["thumb"][1], "kind": data.get("kind"),
            "names": finger_names(len(px["fingers"])), "issues": data.get("issues", []),
            "back_url": f"/work/{work_id}/hand.png?v={v}", "front_url": f"/work/{work_id}/hand_front.png?v={v}"}


def set_fingers(params: dict, log) -> dict:
    """Rig again with finger marks placed by hand (or with no finger bones): no Claude call."""
    work_id = params["work_id"]
    job_dir = assets.WORK / work_id
    data = _load_json(job_dir / "fingers.json") or {}
    rig = _load_json(job_dir / "rig.json")
    req = _load_json(job_dir / "request.json") or {}
    if not data.get("view") or not rig:
        raise RigError("This animation can't have its fingers edited; animate it again.")
    view = data["view"]
    size = view["back"]["size_px"]

    def pt(xy):
        return (max(0.0, min(size, float(xy[0]))), max(0.0, min(size, float(xy[1]))))
    if params.get("none"):
        data = {**data, "kind": "none", "issues": []}
        log("Rigging again without finger bones (set by hand)…")
    else:
        fingers = [[pt(p) for p in f] for f in params["fingers"]]
        if not 2 <= len(fingers) <= 4 or any(len(f) != 4 for f in fingers) or len(params["thumb"]) != 4:
            raise RigError("Each finger and the thumb need their 4 points.")
        found = {"fingers": fingers, "thumb": ("B" if params.get("thumb_view") == "B" else "A", [pt(p) for p in params["thumb"]])}
        data = {**data, "kind": "points", "points": rigmarkers.fingers_to_world(found, view), "count": len(fingers) + 1,
                "px": {"fingers": fingers, "thumb": list(found["thumb"])},
                "issues": rigmarkers.check_fingers(found, size, view["back"]["wrist_px"])}
        log("Rigging again with your finger marks…")
    _save_json(job_dir / "fingers.json", data)
    wanted = [c for c in req.get("clips") or [] if c in CLIPS] or DEFAULT_CLIPS
    if req.get("fingers") == "off":   # editing the fingers means wanting them
        req["fingers"] = "auto"
        _save_json(job_dir / "request.json", req)
    return _rig_and_animate(work_id, rig, wanted, log)
