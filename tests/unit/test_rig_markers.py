"""Rig preparation logic that runs before Blender: joint markers from Claude (fake), their geometric refinement and
sanity check, finger chains, the front/back decision. No Blender here (that's tests/blender). Priority 3."""

from __future__ import annotations

import io

import pytest

import modelcheck
import pipeline
import rigmarkers


# ---------------------------------------------------------------- helpers

def figure_png(size=200):
    """A white '+'-shaped figure on black: torso centred, arms out, two legs."""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (size, size), "black")
    d = ImageDraw.Draw(im)
    d.rectangle((85, 40, 115, 120), fill="white")      # torso
    d.rectangle((30, 50, 170, 62), fill="white")       # arms
    d.rectangle((86, 120, 98, 190), fill="white")      # right leg (image left)
    d.rectangle((102, 120, 114, 190), fill="white")    # left leg
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def good_markers():
    """A straight T-pose on a 768 px render (the character's left = image right)."""
    m = {"chin": (384, 200), "neck": (384, 230), "groin": (384, 420)}
    for s, d in (("l", 1), ("r", -1)):
        m.update({s + "shoulder": (384 + d * 60, 250), s + "elbow": (384 + d * 150, 252), s + "arm": (384 + d * 240, 254),
                  s + "hip": (384 + d * 30, 400), s + "knee": (384 + d * 32, 520), s + "ankle": (384 + d * 34, 640)})
    return {k: {"x": float(x), "y": float(y)} for k, (x, y) in m.items()}


def claude_markers(markers: dict, usable=True, problem="", held=None) -> dict:
    """The answer rigmarkers.locate expects from Claude (schema names, not our keys)."""
    ans = {name: markers[key] for key, (name, _) in rigmarkers.POINTS.items()}
    ans.update(usable=usable, problem=problem,
               held=held or {"hand": "none", "x0": 0, "y0": 0, "x1": 0, "y1": 0})
    return ans


# ---------------------------------------------------------------- Claude's markers (fake)

def test_locate_maps_schema_names_to_our_keys(fake_claude):
    fake_claude.answers["chin"] = claude_markers(good_markers())
    markers, held = rigmarkers.locate(b"png", 768)
    assert set(markers) == set(rigmarkers.POINTS) and markers["lshoulder"] == {"x": 444.0, "y": 250.0}
    assert held is None
    assert "CHARACTER's left" in fake_claude.calls[0][1][-1]["text"]


def test_locate_reports_claudes_problem_when_unusable(fake_claude):
    fake_claude.answers["chin"] = claude_markers(good_markers(), usable=False, problem="two characters")
    with pytest.raises(modelcheck.RigError, match="two characters"):
        rigmarkers.locate(b"png", 768)


@pytest.mark.parametrize("held, expected", [
    ({"hand": "right", "x0": 100, "y0": 100, "x1": 160, "y1": 400}, {"hand": "right", "box": [100.0, 100.0, 160.0, 400.0]}),
    ({"hand": "left", "x0": 100, "y0": 100, "x1": 101, "y1": 400}, None),        # a box too thin to be an object
    ({"hand": "none", "x0": 100, "y0": 100, "x1": 160, "y1": 400}, None),
])
def test_locate_keeps_only_a_real_held_object(fake_claude, held, expected):
    fake_claude.answers["chin"] = claude_markers(good_markers(), held=held)
    assert rigmarkers.locate(b"png", 768)[1] == expected


# ---------------------------------------------------------------- refinement and defaults

def test_refine_makes_markers_symmetric_and_centred():
    m = {k: {"x": 100.0, "y": 100.0} for k in rigmarkers.POINTS}
    m.update(chin={"x": 97, "y": 38}, neck={"x": 103, "y": 45}, groin={"x": 104, "y": 121},
             lshoulder={"x": 118, "y": 56}, rshoulder={"x": 80, "y": 55}, lelbow={"x": 140, "y": 52},
             relbow={"x": 62, "y": 60}, larm={"x": 165, "y": 57}, rarm={"x": 35, "y": 56},
             lhip={"x": 108, "y": 124}, rhip={"x": 92, "y": 124}, lknee={"x": 107, "y": 155},
             rknee={"x": 93, "y": 156}, lankle={"x": 108, "y": 185}, rankle={"x": 92, "y": 186})
    out = rigmarkers.refine(figure_png(), m)
    for k in ("chin", "neck", "groin"):
        assert out[k]["x"] == 100
    for left, right in rigmarkers.PAIRS:
        assert out[left]["x"] - 100 == pytest.approx(100 - out[right]["x"], abs=1e-6)
        assert out[left]["y"] == pytest.approx(out[right]["y"])
        assert out[left]["x"] > 100  # the character's left is on the image's right
    assert 50 <= out["lelbow"]["y"] <= 62  # pulled to the middle of the arm


def test_default_markers_cover_every_joint_inside_the_image():
    prep = {"preview": {"size_px": 768, "ortho_m": 1.98, "centre_z_m": 0.9}, "width_m": 1.3}
    m = rigmarkers.default_markers(prep)
    assert set(m) == set(rigmarkers.POINTS)
    assert all(0 < v["x"] < 768 and 0 < v["y"] < 768 for v in m.values())
    assert m["lshoulder"]["x"] > 384 > m["rshoulder"]["x"]
    assert m["chin"]["y"] < m["neck"]["y"] < m["groin"]["y"] < m["lknee"]["y"] < m["lankle"]["y"]
    assert rigmarkers.check(m) == []      # the defaults themselves pass the sanity check


def test_markers_to_world_centimetres():
    prep = {"preview": {"size_px": 768, "ortho_m": 2.0, "centre_z_m": 1.0}}
    w = rigmarkers.markers_to_world({"a": {"x": 384, "y": 384}, "b": {"x": 768, "y": 0}}, prep)
    assert w["a"] == {"x": 0.0, "y": 100.0} and w["b"] == {"x": 100.0, "y": 200.0}


def test_held_object_box_goes_to_world_metres():
    pv = {"size_px": 768, "ortho_m": 1.98, "centre_z_m": 0.9}
    w = rigmarkers.held_to_world({"hand": "right", "box": [100, 100, 200, 500]}, pv)
    x0, z0, x1, z1 = w["box_m"]
    assert w["side"] == "R" and x0 < x1 < 0 and z0 < z1  # right hand: image left, world -x
    assert rigmarkers.held_to_world({"hand": "both", "box": [600, 100, 700, 300]}, pv)["side"] == "R"
    assert rigmarkers.held_to_world({"hand": "left", "box": [600, 100, 700, 300]}, pv)["side"] == "L"
    assert rigmarkers.held_to_world(None, pv) is None


# ---------------------------------------------------------------- sanity check shown in the marker editor

def test_marker_check_passes_a_clean_pose():
    assert rigmarkers.check(good_markers()) == []


@pytest.mark.parametrize("change, flagged", [
    ({"lelbow": (414, 400)}, "lelbow"),            # elbow dragged down to the hip
    ({"rknee": (352, 380)}, "rknee"),              # knee above the hip
    ({"lknee": (352, 520)}, "lknee"),              # knee on the wrong side
    ({"neck": (384, 190)}, "neck"),                # neck above the chin
    ({"relbow": (330, 252)}, "relbow"),            # elbow almost at the shoulder: uneven split
])
def test_marker_check_flags_bad_markers(change, flagged):
    m = good_markers()
    m.update({k: {"x": float(x), "y": float(y)} for k, (x, y) in change.items()})
    issues = rigmarkers.check(m)
    assert flagged in {k for w in issues for k in w["keys"]}
    assert all(w["message"] and w["message"][0].isupper() for w in issues)


def test_marker_check_flags_markers_off_the_body():
    m = {k: {"x": v["x"] * 200 / 768, "y": v["y"] * 200 / 768} for k, v in good_markers().items()}
    m["larm"] = {"x": 195.0, "y": 5.0}
    off = {k for w in rigmarkers.check(m, figure_png()) for k in w["keys"] if "not on the body" in w["message"]}
    assert "larm" in off


# ---------------------------------------------------------------- fingers

def finger_answer(hand="fingers", n=4, thumb_view="B"):
    pt = {"x": 10.0, "y": 20.0}
    chain = {"root": pt, "joint1": pt, "joint2": pt, "tip": pt}
    return {"hand": hand, "fingers": [chain] * n, "thumb_view": thumb_view, "thumb": chain, "problem": ""}


VIEW = {"back": {"size_px": 640, "scale_m": 0.2, "centre": [0.5, 0.0, 1.0], "right": [1, 0, 0], "up": [0, 1, 0],
                 "view": [0, 0, 1], "wrist_px": [100, 320]},
        "front": {"size_px": 640, "scale_m": 0.2, "centre": [0.5, 0.0, 1.0], "right": [1, 0, 0], "up": [0, 0, 1],
                  "view": [0, -1, 0], "wrist_px": [100, 320]}}


@pytest.mark.parametrize("answer, expected", [
    (finger_answer(), 4),
    (finger_answer(n=3), 3),
    (finger_answer(n=2), 2),
    (finger_answer(hand="mitten"), None),
    (finger_answer(hand="unclear"), None),
    (finger_answer(thumb_view="none"), None),
    (finger_answer(n=1), None),
    (finger_answer(n=5), None),
])
def test_locate_fingers_keeps_only_riggable_hands(monkeypatch, answer, expected):
    monkeypatch.setattr(pipeline, "claude_json", lambda *a, **k: answer)
    found = rigmarkers.locate_fingers(b"png", b"png", VIEW)
    assert (len(found["fingers"]) if found else None) == expected


def test_fingers_map_to_names_and_world_points(monkeypatch):
    monkeypatch.setattr(pipeline, "claude_json", lambda *a, **k: finger_answer(n=3, thumb_view="B"))
    w = rigmarkers.fingers_to_world(rigmarkers.locate_fingers(b"", b"", VIEW), VIEW)
    assert w["names"] == ["middle", "ring", "pinky"]  # a 3-finger cartoon hand keeps its outer fingers
    p = w["fingers"][0][0]
    # pixel (10, 20) on the back view: x = 0.5 + (10/640 - 0.5) * 0.2, on the camera plane, seen along -z
    assert p["p"][0] == pytest.approx(0.5 + (10 / 640 - 0.5) * 0.2) and p["v"] == [0, 0, 1] and p["s"] == 0.2
    assert w["thumb"][0]["v"] == [0, -1, 0]  # the thumb came from the front view


def test_check_fingers_flags_bad_chains():
    def straight(y):
        return [(200, y), (300, y), (380, y), (450, y)]
    good = {"fingers": [straight(200), straight(260), straight(320), straight(380)], "thumb": ("B", straight(300))}
    assert rigmarkers.check_fingers(good, 640, wrist=(100, 300)) == []
    folded = dict(good, fingers=[[(200, 200), (300, 200), (210, 205), (450, 200)]] + good["fingers"][1:])
    assert "folds back" in rigmarkers.check_fingers(folded, 640)[0][1]
    backwards = dict(good, fingers=[[(300, 200), (200, 200), (150, 200), (120, 200)]] + good["fingers"][1:])
    assert "back towards the wrist" in rigmarkers.check_fingers(backwards, 640, wrist=(100, 300))[0][1]
    crossing = dict(good, fingers=[[(200, 200), (300, 230), (380, 290), (450, 330)], straight(260)] + good["fingers"][2:])
    assert any("crosses" in why for _, why in rigmarkers.check_fingers(crossing, 640))


# ---------------------------------------------------------------- front/back decision (Claude + toe cue)

def orient(monkeypatch, tmp_path, answer, toe):
    from PIL import Image
    monkeypatch.setattr(pipeline, "claude_json", lambda *a, **k: dict(answer))
    front = tmp_path / "front.png"
    Image.new("RGB", (8, 8)).save(front)
    return modelcheck.check_orientation({"preview_png": front, "views": {}, "toe_cue": toe})


BASE = {"head": "top", "humanoid": True, "problem": ""}


def test_a_visible_face_beats_the_toe_cue(monkeypatch, tmp_path):
    r = orient(monkeypatch, tmp_path, {**BASE, "front_view": "A", "front_evidence": "face"},
               {"front_reach": 0.02, "back_reach": 0.3})
    assert (r["front_view"], r["front_by"]) == ("A", "claude")


def test_strong_toe_cue_overrides_a_body_only_guess(monkeypatch, tmp_path):
    r = orient(monkeypatch, tmp_path, {**BASE, "front_view": "A", "front_evidence": "body"},
               {"front_reach": 0.02, "back_reach": 0.3})
    assert (r["front_view"], r["front_by"]) == ("C", "toes")


def test_unclear_with_a_weak_cue_follows_the_toes(monkeypatch, tmp_path):
    r = orient(monkeypatch, tmp_path, {**BASE, "front_view": "unclear", "front_evidence": "none"},
               {"front_reach": 0.08, "back_reach": 0.02})
    assert (r["front_view"], r["front_by"]) == ("A", "toes")


def test_unclear_without_a_cue_stays_unclear(monkeypatch, tmp_path):
    r = orient(monkeypatch, tmp_path, {**BASE, "front_view": "unclear", "front_evidence": "none"},
               {"front_reach": 0.03, "back_reach": 0.03})
    assert r["front_by"] == "unclear"


def test_four_views_are_sent_as_one_labelled_grid(monkeypatch, tmp_path):
    from PIL import Image
    paths = {}
    for k in ("front", "right", "back", "left"):
        paths[k] = tmp_path / f"{k}.png"
        Image.new("RGB", (32, 32), "gray").save(paths[k])
    seen = {}

    def fake(content, schema, **kw):
        seen["content"] = content
        return {**BASE, "front_view": "A", "front_evidence": "face"}
    monkeypatch.setattr(pipeline, "claude_json", fake)
    modelcheck.check_orientation({"preview_png": paths["front"], "views": {k: paths[k] for k in ("right", "back", "left")}})
    img, text = seen["content"]
    assert img["source"]["media_type"] == "image/png" and "labelled A-D" in text["text"]


def test_orientation_tables_are_consistent():
    assert set(modelcheck.YAW_FOR_VIEW) == set(modelcheck.VIEW_NAMES) == {"A", "B", "C", "D"}
    assert modelcheck.YAW_FOR_VIEW["A"] == 0 and modelcheck.YAW_FOR_VIEW["C"] == 180
