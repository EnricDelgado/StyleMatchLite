"""Rig + animate the bundled CC0 demo characters with the real Blender (headless), as demo mode does: recorded
orientation, joint markers and finger marks, no download, no Claude. Then measure the animated GLB in Blender
(tests/blender_scripts/blender_check.py) and where the joints sit (bone_centre.py).

Run: .venv/bin/python -m pytest --blender -m blender      (about 1 minute)
Priority 3 (F10): the animation pipeline's promise is "a GLB with the clips you picked, on a skeleton that
fits the character, with fingers when the hand has them"."""

from __future__ import annotations

import json
import struct
import subprocess
import time
from pathlib import Path

import pytest

from qa_support import BLENDER, ROOT

pytestmark = pytest.mark.blender

CLIPS = ["idle", "walk", "wave", "jump"]
CHARS = {
    "polypizza:TFlEjNafR1": {"name": "Cool Bannana Guy", "fingers": True},
    "polypizza:83DpVkzvWk": {"name": "Human Dude Guy", "fingers": False},
}
# Library clips whose feet stay on the floor (blender_check measures the floor for these).
MAX_SIZE_M = 3.5


def glb_json(path: Path) -> dict:
    b = path.read_bytes()
    n = struct.unpack("<I", b[12:16])[0]
    return json.loads(b[20:20 + n])


def blender_script(script: str, *args: str, timeout=300) -> None:
    proc = subprocess.run([BLENDER, "-b", "--factory-startup", "-P", str(ROOT / "tests/blender_scripts" / script),
                           "--", *args], capture_output=True, text=True, timeout=timeout)
    assert proc.returncode == 0 and "Traceback" not in proc.stderr + proc.stdout, (proc.stdout + proc.stderr)[-2000:]


@pytest.fixture(scope="module")
def work(tmp_path_factory):
    """Demo mode with a fresh data folder for the whole module; Claude and the network raise if touched."""
    import animate
    import assets
    import demo
    import pipeline
    import sources
    d = tmp_path_factory.mktemp("blender-work")
    mp = pytest.MonkeyPatch()
    mp.setattr(demo, "ON", True)
    mp.setattr(assets, "WORK", d)
    mp.setattr(animate, "RIG_CACHE", d / "blender_rigs.json")

    def no(*a, **k):
        raise AssertionError("demo mode must not call Claude or the network")
    mp.setattr(pipeline, "claude_json", no)         # every Claude call goes through here
    mp.setattr(sources, "get_json", no)             # every API call of the sources and the model download info
    mp.setattr(assets, "_download", no)             # model downloads
    yield d
    mp.undo()


@pytest.fixture(scope="module")
def animated(work):
    """Each demo character animated once (shared by the tests below): uid -> (result, log, seconds)."""
    import animate
    import demo
    out = {}
    for uid in CHARS:
        log: list[str] = []
        t0 = time.time()
        res = animate.run({"candidate": demo.character(uid)["candidate"], "clips": CLIPS, "manual_markers": False},
                          log.append)
        out[uid] = (res, log, time.time() - t0)
    return out


@pytest.fixture
def same_work(work, monkeypatch):
    """Per-test fixtures point assets.WORK at a new temp folder; tests that reuse the module's jobs undo that."""
    import animate
    import assets
    import demo
    monkeypatch.setattr(assets, "WORK", work)
    monkeypatch.setattr(animate, "RIG_CACHE", work / "blender_rigs.json")
    monkeypatch.setattr(demo, "ON", True)
    return work


# ---------------------------------------------------------------- the animated GLB

@pytest.mark.parametrize("uid", CHARS)
def test_demo_character_is_rigged_and_animated_without_claude(animated, work, uid):
    res, log, seconds = animated[uid]
    assert res["rigger"] == "rigify" and res["can_fix_rig"] is True
    assert res["clip_ids"] == CLIPS and [c["name"] for c in res["clips"]] == ["Idle", "Walk", "Wave", "Jump"]
    assert res["glb_url"].startswith(f"/work/{res['work_id']}/animated.glb")
    assert (work / res["work_id"] / "animated.glb").stat().st_size > 10_000
    assert any("Demo mode" in line and "no Claude" in line for line in log)
    assert log[-1].startswith("Done: 4 animations") and "no third-party service" in log[-1]
    print(f"{CHARS[uid]['name']}: {seconds:.1f} s")


@pytest.mark.parametrize("uid", CHARS)
def test_glb_holds_one_skin_and_exactly_the_clips_picked(animated, work, uid):
    res = animated[uid][0]
    g = glb_json(work / res["work_id"] / "animated.glb")
    assert sorted(a["name"] for a in g["animations"]) == sorted(["Idle", "Walk", "Wave", "Jump"])
    assert len(g["skins"]) == 1
    joints = g["skins"][0]["joints"]
    names = {g["nodes"][j].get("name", "") for j in joints}
    for bone in ("spine", "spine.001", "upper_arm.L", "upper_arm.R", "forearm.L", "hand.R", "thigh.L", "shin.R",
                 "foot.L"):
        assert any(n.endswith(bone) for n in names), bone          # a Rigify-named humanoid skeleton
    for anim in g["animations"]:
        assert anim["channels"] and anim["samplers"]


def finger_bones(g: dict) -> set[str]:
    joints = g["skins"][0]["joints"]
    return {g["nodes"][j]["name"] for j in joints if "f_" in g["nodes"][j].get("name", "")
            or "thumb" in g["nodes"][j].get("name", "")}


def test_character_with_fingers_gets_finger_bones_on_both_hands(animated, work):
    res, log, _ = animated["polypizza:TFlEjNafR1"]
    assert res["fingers"].startswith("on") and "100% inside" in res["fingers"]
    bones = finger_bones(glb_json(work / res["work_id"] / "animated.glb"))
    for side in ("L", "R"):
        assert {f"thumb.0{i}.{side}" for i in (1, 2, 3)} <= bones
        chains = {b.split(".")[0] for b in bones if b.startswith("f_") and b.endswith(side)}
        assert len(chains) >= 2, chains                                       # a 3-finger cartoon hand + thumb
        for c in chains:
            assert {f"{c}.0{i}.{side}" for i in (1, 2, 3)} <= bones            # 3 bones per finger
    left = {b[:-2] for b in bones if b.endswith(".L")}
    assert left == {b[:-2] for b in bones if b.endswith(".R")}                # mirrored
    assert any("fingers animated" in line for line in log)


def test_character_without_fingers_gets_no_finger_bones(animated, work):
    res = animated["polypizza:83DpVkzvWk"][0]
    assert res["fingers"] == "no finger bones"
    assert finger_bones(glb_json(work / res["work_id"] / "animated.glb")) == set()


@pytest.mark.parametrize("uid", CHARS)
def test_every_clip_deforms_the_mesh_sanely(animated, work, uid, tmp_path):
    """Measured inside Blender: no NaN vertices, the mesh never explodes, and standing clips keep the feet near
    the floor."""
    res = animated[uid][0]
    out = tmp_path / "metrics.json"
    blender_script("blender_check.py", str(work / res["work_id"] / "animated.glb"), str(out))
    m = json.loads(out.read_text())
    assert set(m["clips"]) == {"Idle", "Walk", "Wave", "Jump"}
    for name, c in m["clips"].items():
        assert c["frames"] > 0 and not c["nan"], (name, c)
        assert 0.3 < c["max_size_m"] < MAX_SIZE_M, (name, c)
    idle = m["clips"]["Idle"]
    assert -0.10 <= idle["floor_min_m"] <= 0.05 and idle["floor_max_m"] <= 0.08, idle


@pytest.mark.parametrize("uid", CHARS)
def test_joints_sit_inside_the_mesh(animated, work, uid, tmp_path):
    res = animated[uid][0]
    out = tmp_path / "bones.json"
    blender_script("bone_centre.py", str(work / res["work_id"] / "skinned.glb"), str(out))
    bones = json.loads(out.read_text())["bones"]
    body = {k: v for k, v in bones.items() if not any(s in k for s in ("f_", "thumb", "palm", "heel", "toe"))}
    inside = sum(v["inside"] for v in body.values())
    assert inside / len(body) >= 0.9, {k: v for k, v in body.items() if not v["inside"]}


# ---------------------------------------------------------------- follow-up actions on a finished job

def test_animating_the_same_character_again_reuses_its_rig(animated, same_work):
    import animate
    import demo
    log: list[str] = []
    t0 = time.time()
    res = animate.run({"candidate": demo.character("polypizza:83DpVkzvWk")["candidate"], "clips": ["idle"]},
                      log.append)
    assert any("Reusing the rig" in line for line in log)
    assert [c["name"] for c in res["clips"]] == ["Idle"]
    assert time.time() - t0 < animated["polypizza:83DpVkzvWk"][2] + 5


def joint_names(g: dict) -> set[str]:
    return {g["nodes"][j]["name"] for j in g["skins"][0]["joints"]}


def test_changing_the_clips_keeps_the_rig(animated, same_work):
    """Animations…: other clips on the same skeleton. With fingers off the finger bones are left out of the GLB
    (first run found 41 -> 23 joints: the 18 finger bones); the body skeleton stays the same."""
    import animate
    res = animated["polypizza:TFlEjNafR1"][0]
    glb = same_work / res["work_id"] / "animated.glb"
    before_g = glb_json(glb)
    before, fingers = joint_names(before_g), finger_bones(before_g)
    new = animate.set_clips({"work_id": res["work_id"], "clips": ["dance", "not_a_clip"], "fingers": "off"},
                            lambda *_: None)
    g = glb_json(glb)
    assert [a["name"] for a in g["animations"]] == ["Dance"] and new["clip_ids"] == ["dance"]
    assert new["fingers_choice"] == "off" and finger_bones(g) == set()
    assert fingers and joint_names(g) == before - fingers
    back = animate.set_clips({"work_id": res["work_id"], "clips": ["idle"], "fingers": "auto"}, lambda *_: None)
    assert joint_names(glb_json(glb)) == before and back["fingers"].startswith("on")


def test_fix_rig_reopens_the_recorded_markers_and_rigs_again(animated, same_work):
    import animate
    import rigmarkers
    res = animated["polypizza:83DpVkzvWk"][0]
    current = animate.rig_markers({"work_id": res["work_id"]})
    assert current["needs_markers"] and set(current["markers"]) == set(rigmarkers.POINTS)
    assert current["warnings"] == []                       # the recorded markers pass the sanity check
    again = animate.manual({"work_id": res["work_id"], "action": "rig", "mode": "fix", "markers": current["markers"],
                            "confirm": True}, lambda *_: None)
    assert again["rigger"] == "rigify" and again["clips"]


def test_animate_over_http_serves_the_glb(http_server, demo_on, monkeypatch):
    """The whole demo flow through the API: search -> animate a demo character -> download the GLB."""
    import animate
    import assets
    monkeypatch.setattr(animate, "RIG_CACHE", assets.WORK / "blender_rigs.json")
    res = http_server.run_job("/api/jobs", {"description": "x"})["result"]
    cand = next(r for r in res["results"] if r["uid"] == "polypizza:83DpVkzvWk")
    job = http_server.run_job("/api/animate", {"candidate": cand, "clips": ["idle", "walk"]}, timeout=300)
    assert job["status"] == "done", job["error"]
    status, body, headers = http_server.get(job["result"]["glb_url"])
    assert status == 200 and headers["Content-Type"] == "model/gltf-binary" and body[:4] == b"glTF"
    assert http_server.get(f"/work/{job['result']['work_id']}/front.png")[0] == 200


def test_fix_fingers_and_fix_rig_over_http(http_server, demo_on, monkeypatch):
    """The follow-up buttons of the viewer, through the API, on the character with fingers: Fix fingers (same
    marks, then 'no fingers', then bad marks), Animations…, Fix rig (read markers, turn 180°)."""
    import animate
    import assets
    monkeypatch.setattr(animate, "RIG_CACHE", assets.WORK / "blender_rigs.json")
    res = http_server.run_job("/api/jobs", {"description": "x"})["result"]
    cand = next(r for r in res["results"] if r["uid"] == "polypizza:TFlEjNafR1")
    done = http_server.run_job("/api/animate", {"candidate": cand, "clips": ["idle"]}, timeout=300)["result"]
    wid = done["work_id"]
    assert done["finger_marks"] is True

    marks = http_server.get(f"/api/fingers?work_id={wid}")[1]
    assert marks["kind"] == "points" and 2 <= len(marks["fingers"]) <= 4 and len(marks["thumb"]) == 4
    assert marks["names"] and len(marks["names"]) == len(marks["fingers"])
    for img in ("hand.png", "hand_front.png"):
        assert http_server.get(f"/work/{wid}/{img}")[0] == 200

    same = http_server.run_job("/api/rig_fingers", {"work_id": wid, "fingers": marks["fingers"], "thumb": marks["thumb"],
                                                    "thumb_view": marks["thumb_view"]}, timeout=300)
    assert same["status"] == "done" and same["result"]["fingers"].startswith("on")
    none = http_server.run_job("/api/rig_fingers", {"work_id": wid, "none": True}, timeout=300)
    assert none["status"] == "done" and none["result"]["fingers"] == "no finger bones"
    bad = http_server.run_job("/api/rig_fingers", {"work_id": wid, "fingers": [marks["fingers"][0]],
                                                   "thumb": marks["thumb"]}, timeout=300)
    assert bad["status"] == "error" and "4 points" in bad["error"]

    clips = http_server.run_job("/api/clips", {"work_id": wid, "clips": ["wave", "dance"], "fingers": "auto"},
                                timeout=300)
    assert clips["status"] == "done" and [c["name"] for c in clips["result"]["clips"]] == ["Wave", "Dance"]

    markers = http_server.get(f"/api/rig_markers?work_id={wid}")[1]
    assert markers["needs_markers"] and len(markers["markers"]) == 15 and markers["preview_url"].startswith(f"/work/{wid}/")
    flip = http_server.run_job("/api/rig_manual", {"work_id": wid, "action": "flip", "mode": "fix"}, timeout=300)
    assert flip["status"] == "done" and flip["result"]["needs_markers"] and "180" in flip["result"]["message"]
