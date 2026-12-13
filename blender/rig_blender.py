"""Blender (headless) script: rig a prepared character with no third-party service.

blender -b --factory-startup -P rig_blender.py -- <character.fbx> <markers.json> <out.glb> [--finger-points <json>]

- <character.fbx> is prepare.py's output: one mesh, 1.8 m tall, feet at z=0, facing -Y.
- <markers.json> holds the joint markers Claude places on the front render (rigmarkers.py), as
  {"world_cm": {...}} (rig_markers_*.json) or as {"markers_px": {...}} plus a sibling character.json.
- Fits Rigify's "Basic Human" metarig to the markers (used as a plain game skeleton: no control rig,
  since clips are scripted), finds each joint's depth by ray-casting through the mesh, skins it with
  Blender's automatic weights and gives any vertex the heat solver missed to its nearest bone.
- --finger-points: the finger joints marked on close-ups of the left hand (animate.finger_plan, from
  blender/hand_view.py): {"names": [...], "fingers": [[point x4], ...], "thumb": [point x4]}, each point
  {"p": [x, y, z] on the camera plane, "v": view direction, "s": view size}. Each joint's depth is found
  along its view ray, inside the finger; three bones per finger (Rigify names: thumb.01-03, f_index.01-03…)
  are added under each hand, the right hand mirroring the left. Fingers that turn out to be one solid
  block (no gap between neighbours: a mitten with carved or painted fingers) get no bones ("fused").
- Writes <out.glb> (skinned mesh + skeleton, no animation; clips.py adds those) and <out>.json.
"""

import itertools
import json
import sys
from pathlib import Path

import addon_utils
import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.geometry import intersect_point_line

sys.path.insert(0, str(Path(__file__).parent))
import fit_joints  # noqa: E402

argv = sys.argv[sys.argv.index("--") + 1:]
src, markers_path, out_glb = argv[0], argv[1], argv[2]
finger_points = json.loads(Path(argv[argv.index("--finger-points") + 1]).read_text()) if "--finger-points" in argv else None

bpy.ops.wm.read_factory_settings(use_empty=True)
addon_utils.enable("rigify", default_set=True)
bpy.ops.import_scene.fbx(filepath=src)
body = next(o for o in bpy.context.scene.objects if o.type == "MESH")
body.name = "Character"
bpy.context.view_layer.objects.active = body
body.select_set(True)
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

joints = fit_joints.fit(body, fit_joints.load_markers(markers_path))

# ---- build the skeleton from the metarig ---------------------------------------------------------
bpy.ops.object.select_all(action="DESELECT")
bpy.ops.object.armature_basic_human_metarig_add()
rig = bpy.context.object
rig.name = "Armature"
bpy.ops.object.mode_set(mode="EDIT")
eb = rig.data.edit_bones
for extra in ("breast.L", "breast.R", "pelvis.L", "pelvis.R", "heel.02.L", "heel.02.R"):
    eb.remove(eb[extra])

chain = ["spine", "spine.001", "spine.002", "spine.003", "spine.004", "spine.005", "spine.006", "head_top"]
for a, b in zip(chain, chain[1:]):
    eb[a].head, eb[a].tail = joints[a], joints[b]
for side in "LR":
    eb[f"shoulder.{side}"].head = joints[f"shoulder.{side}"]
    eb[f"shoulder.{side}"].tail = joints[f"upper_arm.{side}"]
    arm = [f"upper_arm.{side}", f"forearm.{side}", f"hand.{side}", f"hand_tip.{side}"]
    leg = [f"thigh.{side}", f"shin.{side}", f"foot.{side}", f"toe.{side}", f"toe_tip.{side}"]
    for seq in (arm, leg):
        for a, b in zip(seq, seq[1:]):
            if a in eb:
                eb[a].head, eb[a].tail = joints[a], joints[b]
    eb[f"thigh.{side}"].parent = eb["spine"]


# ---- fingers on the marked points -----------------------------------------------------------------
# Each point lies on a close-up's camera plane; its depth is the middle of the finger the view ray crosses.
def finger_candidates(bvh, pt):
    """Points along the view ray, within the hand's depth, at the centre of a finger: where the distance to
    the surface peaks while inside the mesh (the nearest surface's normal faces away). Marching the ray this
    way works on open or torn meshes, where pairing ray hits as enter/exit doesn't. A ray past the hand's
    depth would reach the legs: never used."""
    p, v = Vector(pt["p"]), Vector(pt["v"]).normalized()
    depth = 0.5 * pt.get("s", 0.25)
    n = 80
    prof = []
    for i in range(n + 1):
        q = p + v * (depth - 2 * depth * i / n)
        loc, nrm, _, d = bvh.find_nearest(q)
        inside = loc is not None and (q - loc).dot(nrm) < 0
        prof.append((q, d if inside else -1.0))
    mids = []
    for i in range(1, n):
        q, d = prof[i]
        if d > 0 and d >= prof[i - 1][1] and d >= prof[i + 1][1]:
            mids.append((d, q))
    mids.sort(key=lambda x: -x[0])
    out = [q for _, q in mids[:4]]
    if not out:   # missed (a fingertip at the silhouette's edge): the nearest surface, if it's close
        loc, nrm, _, d = bvh.find_nearest(p)
        if loc is not None and d <= depth:
            out = [loc - nrm.normalized() * 0.004]
    return out


def lift_chain(bvh, pts, start):
    """The joints of one finger: of all the stretches each ray crosses, the combination that makes the
    straightest, most continuous chain from `start` (the wrist) to the tip."""
    cands = [finger_candidates(bvh, pt) for pt in pts]
    if any(not c for c in cands):
        return None
    best, best_cost = None, None
    for combo in itertools.product(*cands):
        chain = [start, *combo]
        segs = [chain[i + 1] - chain[i] for i in range(len(chain) - 1)]
        if any(sg.length < 1e-5 for sg in segs[1:]):
            continue
        turn = sum(segs[i].angle(segs[i + 1]) for i in range(0, len(segs) - 1))
        cost = turn + 2.0 * (combo[0] - start).length
        if best_cost is None or cost < best_cost:
            best, best_cost = list(combo), cost
    return best


def fused(bvh, placed, names):
    """Fingers that are one solid block (a mitten whose fingers are only carved or painted on): between
    neighbouring fingers, halfway along them, there is mesh and no gap. Close-ups can make grooves and texture
    look like fingers; finger bones in a solid block tear it apart, so such a hand gets none."""
    def inside(q):
        loc, nrm, _, _ = bvh.find_nearest(q)
        return loc is not None and (q - loc).dot(nrm) < 0
    pairs = [(a, b) for a, b in zip(names, names[1:]) if a in placed and b in placed]
    if not pairs:
        return False
    hits = [inside(placed[a][j].lerp(placed[b][j], t)) for a, b in pairs for j in (1, 2) for t in (0.35, 0.5, 0.65)]
    return sum(hits) >= 0.8 * len(hits)   # mostly mesh: a stray sample (an inner seam) doesn't decide it


finger_report = {}
if finger_points:
    bvh = BVHTree.FromObject(body, bpy.context.evaluated_depsgraph_get())
    wrist = Vector(joints["hand.L"])
    chains = {"thumb": finger_points["thumb"], **dict(zip(finger_points["names"], finger_points["fingers"]))}
    placed = {}
    for name, pts in chains.items():
        js = lift_chain(bvh, pts, wrist)
        if js is None or any((j - wrist).length > 3 * pts[0].get("s", 0.25) for j in js):
            finger_report[name] = "missed the mesh"
            continue
        placed[name] = js
    if len(placed) == len(chains) and fused(bvh, placed, finger_points["names"]):
        finger_report = {n: "fused" for n in placed}
    elif len(placed) == len(chains):   # all or nothing: a hand with some fingers missing animates badly
        for side, sx in (("L", 1), ("R", -1)):
            for name, pts in placed.items():
                mirrored = [Vector((p.x * sx, p.y, p.z)) for p in pts]
                parent = eb[f"hand.{side}"]
                for i in range(3):
                    b = eb.new(f"thumb.0{i + 1}.{side}" if name == "thumb" else f"f_{name}.0{i + 1}.{side}")
                    b.head, b.tail = mirrored[i], mirrored[i + 1]
                    b.parent = parent
                    b.use_connect = i > 0
                    b.use_deform = True
                    parent = b
        finger_report = {n: "placed" for n in placed}

# Consistent bone rolls, so one clip script means the same motion on every character.
bpy.ops.armature.select_all(action="DESELECT")
for b in eb:
    b.select = b.select_head = b.select_tail = not b.name.startswith(("upper_arm", "forearm", "hand", "shoulder"))
bpy.ops.armature.calculate_roll(type="GLOBAL_NEG_Y")
# Arms: local Z lies in the body's front plane, pointing up, so rotating about local X raises or
# lowers the arm sideways (never forwards) whatever the rest pose (T or A).
for b in eb:
    if b.name.startswith(("upper_arm", "forearm", "hand", "shoulder")):
        z = (b.tail - b.head).normalized().cross(Vector((0, 1, 0)))
        if z.length > 1e-6:
            b.align_roll(z if z.z >= 0 else -z)
bpy.ops.object.mode_set(mode="OBJECT")

# ---- skin ---------------------------------------------------------------------------------------
bpy.ops.object.select_all(action="DESELECT")
body.select_set(True)
rig.select_set(True)
bpy.context.view_layer.objects.active = rig
bpy.ops.object.parent_set(type="ARMATURE_AUTO")

def unweighted_verts():
    return fit_joints.unweighted(body)


# The heat solver gives up silently on messy meshes (many loose parts, holes, overlaps): sometimes on
# the whole mesh. Then weight a watertight voxel-remeshed copy instead and transfer its weights back.
proxy_used = False
if len(unweighted_verts()) > 0.02 * len(body.data.vertices):
    proxy_used = True
    for g in list(body.vertex_groups):
        body.vertex_groups.remove(g)
    proxy = body.copy()
    proxy.data = body.data.copy()
    proxy.modifiers.clear()
    proxy.parent = None
    bpy.context.scene.collection.objects.link(proxy)
    rm = proxy.modifiers.new("remesh", "REMESH")
    rm.mode, rm.voxel_size = "VOXEL", 0.012
    bpy.context.view_layer.objects.active = proxy
    bpy.ops.object.modifier_apply(modifier=rm.name)
    bpy.ops.object.select_all(action="DESELECT")
    proxy.select_set(True)
    rig.select_set(True)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.parent_set(type="ARMATURE_AUTO")
    for g in proxy.vertex_groups:
        body.vertex_groups.new(name=g.name)
    dt = body.modifiers.new("weights", "DATA_TRANSFER")
    dt.object, dt.use_vert_data = proxy, True
    dt.data_types_verts = {"VGROUP_WEIGHTS"}
    dt.vert_mapping = "POLYINTERP_NEAREST"
    dt.layers_vgroup_select_src, dt.layers_vgroup_select_dst = "ALL", "NAME"
    bpy.context.view_layer.objects.active = body
    while body.modifiers[0] != dt:  # the data transfer must run before the armature modifier
        bpy.ops.object.modifier_move_up(modifier=dt.name)
    bpy.ops.object.modifier_apply(modifier=dt.name)
    bpy.data.objects.remove(proxy, do_unlink=True)

# Whatever is still unweighted goes fully to its nearest bone segment.
segs = [(b.name, rig.matrix_world @ b.head_local, rig.matrix_world @ b.tail_local) for b in rig.data.bones]
unweighted = unweighted_verts()
for v in unweighted:
    co = body.matrix_world @ v.co
    best, best_d = None, 1e9
    for name, h, t in segs:
        p, f = intersect_point_line(co, h, t)
        p = h if f < 0 else t if f > 1 else p
        d = (co - p).length
        if d < best_d:
            best, best_d = name, d
    vg = body.vertex_groups.get(best) or body.vertex_groups.new(name=best)
    vg.add([v.index], 1.0, "REPLACE")

bpy.ops.export_scene.gltf(filepath=out_glb, export_format="GLB", export_animations=False,
                          export_skins=True, export_yup=True)

report = {
    "rigger": "rigify",
    "bones": len(rig.data.bones),
    "vertices": len(body.data.vertices),
    "unweighted_fixed": len(unweighted),
    "proxy_weights": proxy_used,
    "joints": {k: [round(c, 3) for c in v] for k, v in joints.items()},
    "fingers": finger_report or None,
}
Path(out_glb).with_suffix(".json").write_text(json.dumps(report, indent=1))
print("RIGGED", json.dumps({k: report[k] for k in ("bones", "vertices", "unweighted_fixed", "proxy_weights")}))
