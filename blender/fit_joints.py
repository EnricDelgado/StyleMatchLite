"""Used by the Blender rig script: turn the front-view joint markers (rigmarkers.py) into 3D joint positions.

Markers (character's left = image right = +X): chin, larm/rarm (wrists), lelbow/relbow, lknee/rknee,
groin (plus neck, shoulders, hips and ankles when present). Accepted files: rig_markers_*.json
({"world_cm": ...}), or {"markers_px": ...} next to prepare.py's character.json.
"""

import json
from pathlib import Path

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree


def load_markers(markers_path: str) -> dict:
    """Markers as {name: (x_m, z_m)} in world metres."""
    data = json.loads(Path(markers_path).read_text())
    if "world_cm" in data:
        src = data["world_cm"]
        return {k: (v["x"] / 100.0, v["y"] / 100.0) for k, v in src.items() if isinstance(v, dict)}
    meta = json.loads((Path(markers_path).parent / "character.json").read_text())["preview"]
    size, n = meta["ortho_m"], meta["size_px"]
    px = data.get("markers_px") or data.get("pixels") or data
    return {k: ((v["x"] / n - 0.5) * size, meta["centre_z_m"] + (0.5 - v["y"] / n) * size) for k, v in px.items()}


def inside(bvh, p) -> bool:
    """Whether p is inside the mesh: the nearest surface faces away from it. Works on open and torn meshes and on
    separate shells (a wristband, hair over the neck), where counting ray crossings doesn't."""
    loc, nrm, _, _ = bvh.find_nearest(p)
    return loc is not None and (p - loc).dot(nrm) < 0


def regions_y(bvh, x, z, y0, y1, n=300, min_half=0.003) -> list:
    """The pieces of mesh a front-to-back line through (x, z) crosses, from y0 to y1: for each stretch that's
    inside the mesh, {"a", "b"} (where it starts and ends) and "y", its middle (where the distance to the surface
    peaks, i.e. the centre of the limb, neck or finger there), "d" that distance. Shells thinner than min_half
    (clothes, a wristband, a hair card) are left out."""
    out, cur = [], None
    for i in range(n + 1):
        y = y0 + (y1 - y0) * i / n
        q = Vector((x, y, z))
        loc, nrm, _, d = bvh.find_nearest(q)
        if loc is not None and (q - loc).dot(nrm) < 0:
            if cur is None:
                cur = {"a": y, "b": y, "y": y, "d": d}
            cur["b"] = y
            if d > cur["d"]:
                cur["y"], cur["d"] = y, d
        elif cur is not None:
            out.append(cur)
            cur = None
    if cur is not None:
        out.append(cur)
    return [r for r in out if r["d"] >= min_half]


def centre_y(bvh, x, z, y0, y1, near=None):
    """Depth of the middle of the body part at (x, z): of the pieces of mesh the front-to-back line crosses, the
    one containing (or nearest to) `near` (the neighbouring joint's depth, so an arm joint stays in the arm and a
    neck joint in the neck, not in the hair behind it); the thickest one when there's no neighbour. None if the
    line misses the mesh."""
    rs = regions_y(bvh, x, z, y0, y1)
    if not rs:
        return None
    if near is None:
        return max(rs, key=lambda r: r["d"])["y"]
    return min(rs, key=lambda r: 0 if r["a"] <= near <= r["b"] else min(abs(r["a"] - near), abs(r["b"] - near)))["y"]


def fit(body, mk: dict) -> dict:
    """Joint name -> Vector, named after Rigify's Basic Human bones (each bone's head), plus
    head_top, hand_tip.L/R and toe_tip.L/R. Depth (Y) comes from ray-casting through the mesh."""
    verts = [body.matrix_world @ v.co for v in body.data.vertices]
    top = max(v.z for v in verts)
    bvh = BVHTree.FromObject(body, bpy.context.evaluated_depsgraph_get())

    y0, y1 = min(v.y for v in verts) - 0.02, max(v.y for v in verts) + 0.02

    def depth_at(x, z, near=None, fallback=0.0):
        """Middle of the body part at (x, z), front to back, in the piece of mesh nearest `near` (see centre_y)."""
        y = centre_y(bvh, x, z, y0, y1, near)
        return fallback if y is None else y

    def front_at(x, z):
        loc = bvh.ray_cast(Vector((x, -50.0, z)), Vector((0, 1, 0)))[0]
        return loc.y if loc else None

    # Map the metarig's landmark heights onto the character's piecewise-linearly, so a chunky
    # character with short legs gets short legs (metarig: knee 0.537, crotch 0.93, chin 1.72, top 1.98).
    knee_z = (mk["lknee"][1] + mk["rknee"][1]) / 2
    land = [(0.0, 0.0), (0.537, knee_z), (0.93, mk["groin"][1]), (1.72, mk["chin"][1]), (1.98, top)]

    def zmap(z):
        for (a0, b0), (a1, b1) in zip(land, land[1:]):
            if z <= a1:
                return b0 + (z - a0) / (a1 - a0) * (b1 - b0)
        return land[-1][1]

    def P(x, z, after=None):
        """The joint at (x, z) on the front view, at the depth of the body part there; `after`: the joint before
        it in the chain, whose piece of mesh it should stay in."""
        return Vector((x, depth_at(x, z, None if after is None else after.y), z))

    j = {}
    full = all(k in mk for k in ("neck", "lshoulder", "rshoulder", "lhip", "rhip", "lankle", "rankle"))
    if full:
        # 15-point set (rigmarkers.py): every joint is placed, the spine is spread between hips and neck
        # at the metarig's proportions.
        hip_z, neck_z, chin_z = (mk["lhip"][1] + mk["rhip"][1]) / 2, mk["neck"][1], mk["chin"][1]
        # Characters without a neck (a big head sitting on the shoulders) get a neck marker below the shoulder
        # joints; a rig built like that bends the chest forward and binds the head to the collarbones.
        # The neck base is never below the shoulder joints, and the chin stays above the neck.
        shoulder_z = (mk["lshoulder"][1] + mk["rshoulder"][1]) / 2
        neck_z = max(neck_z, shoulder_z + 0.03)
        chin_z = max(chin_z, neck_z + 0.04)
        root_z = hip_z - 0.06 * (neck_z - hip_z)
        prev = None
        for name, f in [("spine", 0.0), ("spine.001", 0.227), ("spine.002", 0.437), ("spine.003", 0.704),
                        ("spine.004", 1.0)]:
            prev = j[name] = P(0.0, root_z + f * (neck_z - root_z), prev)
        j["spine.005"] = P(0.0, chin_z, j["spine.004"])
        j["spine.006"] = P(0.0, chin_z + 0.235 * (top - chin_z), j["spine.005"])
        return _limbs_full(j, mk, P, front_at, top)
    prev = None
    for name, zm in [("spine", 1.01), ("spine.001", 1.157), ("spine.002", 1.293), ("spine.003", 1.466),
                     ("spine.004", 1.658), ("spine.005", 1.72), ("spine.006", 1.781)]:
        prev = j[name] = P(0.0, zmap(zm), prev)
    j["head_top"] = Vector((0.0, j["spine.006"].y, top))

    for side, p in (("L", "l"), ("R", "r")):
        wx, wz = mk[f"{p}arm"]
        ex, ez = mk[f"{p}elbow"]
        # Shoulder joint: continue the forearm line back by ~0.9 forearm lengths, never inside the neck.
        fx, fz = wx - ex, wz - ez
        sx = ex - 0.9 * fx
        if abs(sx) < 0.35 * abs(ex):
            sx = 0.35 * ex
        sz = ez - 0.9 * fz * (abs(ex - sx) / max(abs(fx), 1e-6))
        j[f"upper_arm.{side}"] = P(sx, sz)
        j[f"forearm.{side}"] = P(ex, ez, j[f"upper_arm.{side}"])
        j[f"hand.{side}"] = P(wx, wz, j[f"forearm.{side}"])
        j[f"hand_tip.{side}"] = j[f"hand.{side}"] + (j[f"hand.{side}"] - j[f"forearm.{side}"]) * 0.35
        j[f"shoulder.{side}"] = Vector((0.02 if side == "L" else -0.02, j["spine.003"].y, sz + 0.01))

        kx, kz = mk[f"{p}knee"]
        j[f"thigh.{side}"] = P(kx, zmap(1.072))
        j[f"shin.{side}"] = P(kx, kz, j[f"thigh.{side}"])
        ankle_z = zmap(0.085)
        j[f"foot.{side}"] = P(kx, ankle_z, j[f"shin.{side}"])
        toe_z = max(0.02, ankle_z * 0.25)
        toe_front = front_at(kx, toe_z)
        ay = j[f"foot.{side}"].y
        tip_y = toe_front if toe_front is not None and toe_front < ay else ay - 0.12
        j[f"toe.{side}"] = Vector((kx, ay + (tip_y - ay) * 0.6, toe_z))
        j[f"toe_tip.{side}"] = Vector((kx, tip_y, toe_z))
    return j


def _limbs_full(j, mk, P, front_at, top):
    j["head_top"] = Vector((0.0, j["spine.006"].y, top))
    for side, p in (("L", "l"), ("R", "r")):
        sx, sz = mk[f"{p}shoulder"]
        j[f"upper_arm.{side}"] = P(sx, sz)
        j[f"forearm.{side}"] = P(*mk[f"{p}elbow"], j[f"upper_arm.{side}"])
        j[f"hand.{side}"] = P(*mk[f"{p}arm"], j[f"forearm.{side}"])
        j[f"hand_tip.{side}"] = j[f"hand.{side}"] + (j[f"hand.{side}"] - j[f"forearm.{side}"]) * 0.35
        j[f"shoulder.{side}"] = Vector((0.02 if side == "L" else -0.02, j["spine.003"].y,
                                        min(sz + 0.01, j["spine.004"].z)))
        j[f"thigh.{side}"] = P(*mk[f"{p}hip"])
        j[f"shin.{side}"] = P(*mk[f"{p}knee"], j[f"thigh.{side}"])
        ax, az = mk[f"{p}ankle"]
        j[f"foot.{side}"] = P(ax, az, j[f"shin.{side}"])
        toe_z = max(0.02, az * 0.25)
        toe_front = front_at(ax, toe_z)
        ay = j[f"foot.{side}"].y
        tip_y = toe_front if toe_front is not None and toe_front < ay else ay - 0.12
        j[f"toe.{side}"] = Vector((ax, ay + (tip_y - ay) * 0.6, toe_z))
        j[f"toe_tip.{side}"] = Vector((ax, tip_y, toe_z))
    return j


def unweighted(body) -> list:
    return [v for v in body.data.vertices if not any(g.weight > 1e-4 for g in v.groups)]
