"""Animation pipeline logic that doesn't need Blender: the clip table and the bundled CC0 animation library,
reading a model's own rig, marker clean-up, rig info of old jobs and the per-model rig cache. Priority 3."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

import animate
import modelcheck
import rigmarkers
from qa_support import ROOT


def glb_json(path: Path) -> dict:
    b = path.read_bytes()
    n = struct.unpack("<I", b[12:16])[0]
    return json.loads(b[20:20 + n])


def write_glb(path: Path, gltf: dict) -> Path:
    js = json.dumps(gltf).encode()
    js += b" " * (-len(js) % 4)
    path.write_bytes(b"glTF" + struct.pack("<II", 2, 20 + len(js)) + struct.pack("<I", len(js)) + b"JSON" + js)
    return path


# ---------------------------------------------------------------- clip table and library

def test_clip_table_matches_the_library():
    table = json.loads((ROOT / "assets/animations/clips.json").read_text())
    ids = [c["id"] for c in table["clips"]]
    assert len(ids) == len(set(ids)) and set(table["default"]) <= set(ids)
    actions = {a["name"] for a in glb_json(animate.ANIM_LIBRARY)["animations"]}
    used = {seg[0] for c in table["clips"] for seg in c["segments"]}
    assert used <= actions, used - actions
    assert actions - used <= {"A_TPose"}  # every animation of the pack is offered
    assert animate.CLIPS == ids


def test_clip_menu_served_to_the_page():
    menu = animate.clip_menu()
    assert [c["id"] for c in menu["clips"]] == animate.CLIPS
    assert menu["default"] == animate.DEFAULT_CLIPS and set(menu["default"]) <= set(animate.CLIPS)
    assert all("group" in c for c in menu["clips"])


def test_animation_library_licence_is_bundled():
    lic = ROOT / "assets/animations/UAL1_LICENSE.txt"
    assert lic.exists() and "CC0" in lic.read_text().upper()


# ---------------------------------------------------------------- a model's own rig

def test_own_rig_reads_skins_and_animations_from_glb(tmp_path):
    info = animate.own_rig(animate.ANIM_LIBRARY)
    assert info["bones"] > 20 and len(info["animations"]) == 43
    glb = write_glb(tmp_path / "rigged.glb", {"asset": {"version": "2.0"}, "skins": [{"joints": [0, 1, 2]}, {"joints": [0]}],
                                              "animations": [{"name": "Idle"}, {}]})
    assert animate.own_rig(glb) == {"bones": 3, "animations": ["Idle", ""]}


def test_own_rig_without_a_skin_or_readable_file_is_empty(tmp_path):
    plain = tmp_path / "plain.gltf"
    plain.write_text(json.dumps({"asset": {"version": "2.0"}, "meshes": []}))
    assert animate.own_rig(plain) == {}
    assert animate.own_rig(tmp_path / "missing.glb") == {}
    (tmp_path / "broken.glb").write_bytes(b"glTF\x02")
    assert animate.own_rig(tmp_path / "broken.glb") == {}
    (tmp_path / "model.fbx").write_bytes(b"x")
    assert animate.own_rig(tmp_path / "model.fbx") == {}


# ---------------------------------------------------------------- markers from the editor

def test_clean_markers_clamps_and_rejects_missing():
    good = {k: {"x": -5, "y": 9999} for k in rigmarkers.POINTS}
    out = animate._clean_markers(good, 768)
    assert out["chin"] == {"x": 1.0, "y": 767.0} and set(out) == set(rigmarkers.POINTS)
    del good["neck"]
    with pytest.raises(modelcheck.RigError, match="neck"):
        animate._clean_markers(good, 768)
    with pytest.raises(modelcheck.RigError):
        animate._clean_markers(None, 768)


def test_clean_markers_rejects_non_numbers():
    bad = {k: {"x": 10, "y": 10} for k in rigmarkers.POINTS}
    bad["chin"] = {"x": "ten", "y": 10}
    with pytest.raises((modelcheck.RigError, ValueError, TypeError)):
        animate._clean_markers(bad, 768)


# ---------------------------------------------------------------- per-model rig cache

@pytest.fixture
def work():
    return animate.assets.WORK      # tmp dir (autouse app_dirs fixture)


CAND = {"uid": "sketchfab:abc", "name": "Hero"}


def rigged_job(work: Path, wid: str) -> tuple[Path, dict]:
    """A finished job as _rig_and_animate leaves it: prepared files, skinned GLB and rig.json."""
    d = work / wid
    (d / "source").mkdir(parents=True)
    (d / "source" / "model.glb").write_bytes(b"x")
    for f in ("skinned.glb", "character.fbx", "front.png", "animated.glb", "job.json", "request.json"):
        (d / f).write_bytes(b"x")
    (d / "character.json").write_text(json.dumps({"preview": {"size_px": 768}}))
    rig = {"prep_dir": wid, "size_px": 768, "extra_yaw": 180, "roll": 0.0, "model": f"{wid}/source/model.glb",
           "markers_px": {"chin": {"x": 1, "y": 2}}, "rigger": "rigify"}
    (d / "rig.json").write_text(json.dumps(rig))
    return d, rig


def test_rig_cache_copies_the_rig_into_the_new_job(work):
    _, rig = rigged_job(work, "aaa111")
    animate._remember_rig(CAND, "aaa111", rig)
    (work / "bbb222").mkdir()
    logs = []
    reused = animate._reuse_rig(CAND, "bbb222", logs.append)
    assert reused["prep_dir"] == "bbb222" and reused["model"] == "bbb222/source/model.glb"
    assert reused["markers_px"] == rig["markers_px"] and reused["extra_yaw"] == 180
    new = work / "bbb222"
    assert (new / "skinned.glb").exists() and (new / "character.fbx").exists()
    # the old job's outputs and request are not carried over
    assert not (new / "animated.glb").exists() and not (new / "job.json").exists() and not (new / "request.json").exists()
    assert json.loads((new / "rig.json").read_text())["prep_dir"] == "bbb222"
    assert "Reusing the rig" in logs[0]


def test_rig_cache_is_per_model(work):
    _, rig = rigged_job(work, "aaa111")
    animate._remember_rig(CAND, "aaa111", rig)
    assert animate._reuse_rig({"uid": "sketchfab:other", "name": "X"}, "ddd444", lambda *_: None) is None
    assert animate._reuse_rig({"name": "no uid"}, "ddd444", lambda *_: None) is None


def test_rig_cache_ignores_older_versions(work, monkeypatch):
    _, rig = rigged_job(work, "aaa111")
    animate._remember_rig(CAND, "aaa111", rig)
    monkeypatch.setattr(animate, "RIG_VERSION", animate.RIG_VERSION + 1)
    assert animate._reuse_rig(CAND, "bbb222", lambda *_: None) is None


@pytest.mark.parametrize("gone", ["skinned.glb", "character.fbx", "character.json", "front.png", "rig.json"])
def test_rig_cache_ignores_a_rig_whose_files_are_gone(work, gone):
    d, rig = rigged_job(work, "aaa111")
    animate._remember_rig(CAND, "aaa111", rig)
    (d / gone).unlink()
    assert animate._reuse_rig(CAND, "bbb222", lambda *_: None) is None


def test_rig_cache_survives_a_corrupt_cache_file(work):
    animate.RIG_CACHE.write_text("{not json")
    assert animate._reuse_rig(CAND, "bbb222", lambda *_: None) is None
    _, rig = rigged_job(work, "aaa111")
    animate._remember_rig(CAND, "aaa111", rig)            # rewrites it
    assert json.loads(animate.RIG_CACHE.read_text())[CAND["uid"]]["work_id"] == "aaa111"


def test_sketchfab_download_without_token_says_so(tmp_path):
    with pytest.raises(RuntimeError, match="SKETCHFAB_API_TOKEN"):
        animate.assets.fetch_model({"source": "sketchfab", "uid": "sketchfab:abc", "source_label": "Sketchfab"}, tmp_path)


def test_polyhaven_models_cannot_be_downloaded_for_animation(tmp_path):
    with pytest.raises(RuntimeError, match="isn't supported"):
        animate.assets.fetch_model({"source": "polyhaven", "uid": "polyhaven:x", "source_label": "Poly Haven"}, tmp_path)


def test_unsafe_zip_paths_are_refused(tmp_path):
    import zipfile
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("../../escape.txt", "x")
    with pytest.raises(RuntimeError, match="unsafe path"):
        animate.assets._safe_extract(z, tmp_path / "out")
    assert not (tmp_path.parent / "escape.txt").exists()


@pytest.mark.bug("BUG-03")   # fixed by DEV at 10:48 (Path.is_relative_to on the resolved path)
def test_zip_paths_into_a_sibling_folder_with_the_same_prefix_are_refused(tmp_path):
    import zipfile
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("../out-evil/payload.txt", "x")
    with pytest.raises(RuntimeError, match="unsafe path"):
        animate.assets._safe_extract(z, tmp_path / "out")


@pytest.mark.bug("BUG-03")
def test_a_normal_nested_zip_still_extracts_after_the_fix(tmp_path):
    """Regression check for the BUG-03 fix: ordinary archives (folders, ./ prefixes) are not refused."""
    import zipfile
    z = tmp_path / "model.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("scene.gltf", "{}")
        f.writestr("textures/base.png", "x")
        f.writestr("./textures/normal.png", "x")
    animate.assets._safe_extract(z, tmp_path / "out")
    assert (tmp_path / "out" / "scene.gltf").exists() and (tmp_path / "out" / "textures" / "normal.png").exists()


@pytest.mark.bug("BUG-03")
def test_absolute_zip_paths_are_refused(tmp_path):
    import zipfile
    z = tmp_path / "abs.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr(zipfile.ZipInfo("/etc/evil.txt"), "x")
    try:
        animate.assets._safe_extract(z, tmp_path / "out")
    except RuntimeError:
        return
    # zipfile itself strips the leading "/": then the file must have landed inside the target folder
    assert (tmp_path / "out" / "etc" / "evil.txt").exists()
