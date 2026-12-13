"""Blender (headless) script for tests/replay.py: measure every clip of an animated GLB.

blender -b --factory-startup -P tests/blender_check.py -- <animated.glb> <metrics.json> [--render <dir> <clip,clip,...>]

For every clip: frame count, whether any deformed vertex is NaN, the largest size of the deformed mesh (an
exploding rig shows up here), and for clips that keep both feet on the floor the lowest point of the mesh per
frame (feet sinking into or floating above the floor). --render writes one small 3/4-view PNG per listed clip,
at the frame that shows the most (see POSE_AT).
"""

import json
import math
import sys
from pathlib import Path

import bpy
import numpy as np

argv = sys.argv[sys.argv.index("--") + 1:]
glb, out_json = argv[0], argv[1]
render_dir = Path(argv[argv.index("--render") + 1]) if "--render" in argv else None
render_clips = argv[argv.index("--render") + 2].split(",") if "--render" in argv else []

# Clips that stand on the floor the whole time (no jumps, rolls, swimming, sitting, kneeling or falling).
GROUNDED = {"Idle", "Walk", "WalkFormal", "Run", "Sprint", "Crouch", "CrouchWalk", "Talk", "PistolIdle", "SwordIdle"}
POSE_AT = {"Jump": 0.45, "Walk": 0.25, "Run": 0.25, "Sprint": 0.25}  # fraction of the clip to render

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.fps = 30
bpy.ops.import_scene.gltf(filepath=glb)
rig = next(o for o in scene.objects if o.type == "ARMATURE")
# Only the skinned character: the glTF importer adds an "Icosphere" mesh of its own as a bone display shape.
meshes = [o for o in scene.objects if o.type == "MESH" and any(m.type == "ARMATURE" for m in o.modifiers)]
rig.animation_data_create()
for t in list(rig.animation_data.nla_tracks):
    rig.animation_data.nla_tracks.remove(t)


def mesh_points():
    dg = bpy.context.evaluated_depsgraph_get()
    pts = []
    for o in meshes:
        ev = o.evaluated_get(dg)
        me = ev.to_mesh()
        co = np.empty(len(me.vertices) * 3)
        me.vertices.foreach_get("co", co)
        mw = np.array(ev.matrix_world)
        pts.append(co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3])
        ev.to_mesh_clear()
    return np.concatenate(pts)


clips = {}
for act in bpy.data.actions:
    name = act.name.split("|")[-1]
    rig.animation_data.action = act
    f0, f1 = int(act.frame_range[0]), int(act.frame_range[1])
    grounded = name in GROUNDED
    frames = range(f0, f1 + 1, 2) if grounded else sorted({f0, (f0 + f1) // 3, 2 * (f0 + f1) // 3, f1})
    nan, size, lows = False, 0.0, []
    for f in frames:
        scene.frame_set(f)
        p = mesh_points()
        if not np.isfinite(p).all():
            nan = True
            continue
        size = max(size, float((p.max(axis=0) - p.min(axis=0)).max()))
        lows.append(float(p[:, 2].min()))
    clips[name] = {"frames": f1 - f0, "nan": nan, "max_size_m": round(size, 3)}
    if grounded and lows:
        clips[name]["floor_min_m"] = round(min(lows), 4)
        clips[name]["floor_max_m"] = round(max(lows), 4)

# Head rigidity: in Idle, how far the head's vertices (>= 50% weighted to the head bone) end up from where the
# head bone alone would put them. ~0 for a head that moves as one piece; large when other bones (collarbones,
# arms) pull part of it, as on characters without a neck.
head_error = None
head_pb = next((rig.pose.bones[n] for n in ("head.x", "Head", "head", "DEF-head", "spine.005") if n in rig.pose.bones), None)
idle = next((a for a in bpy.data.actions if a.name.split("|")[-1] == "Idle"), None)
if head_pb and idle:
    rig.animation_data.action = None
    rig.data.pose_position = "REST"
    scene.frame_set(0)
    rest = mesh_points()
    sel, start = [], 0
    for o in meshes:
        g = o.vertex_groups.get(head_pb.name)
        for v in o.data.vertices:
            if g and any(x.group == g.index and x.weight >= 0.5 for x in v.groups):
                sel.append(start + v.index)
        start += len(o.data.vertices)
    if sel:
        rig.data.pose_position = "POSE"
        rig.animation_data.action = idle
        f0, f1 = idle.frame_range
        scene.frame_set(int((f0 + f1) / 2))
        now = mesh_points()
        W = np.array(rig.matrix_world)
        M = W @ np.array(head_pb.matrix @ head_pb.bone.matrix_local.inverted()) @ np.linalg.inv(W)
        pred = rest[sel] @ M[:3, :3].T + M[:3, 3]
        err = np.linalg.norm(now[sel] - pred, axis=1)
        head_error = {"median_cm": round(float(np.median(err)) * 100, 2), "p95_cm": round(float(np.percentile(err, 95)) * 100, 2)}
Path(out_json).write_text(json.dumps({"clips": clips, "bones": len(rig.data.bones), "head_error": head_error}, indent=1))

if render_dir:
    render_dir.mkdir(parents=True, exist_ok=True)
    cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
    scene.collection.objects.link(cam)
    cam.data.type, cam.data.ortho_scale = "ORTHO", 2.6
    cam.location, cam.rotation_euler = (3.2, -5.5, 1.0), (math.radians(88), 0, math.radians(30))
    scene.camera = cam
    floor = bpy.data.meshes.new("floor")
    floor.from_pydata([(-2, -2, 0), (2, -2, 0), (2, 2, 0), (-2, 2, 0)], [], [(0, 1, 2, 3)])
    scene.collection.objects.link(bpy.data.objects.new("floor", floor))
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.color_type = "TEXTURE"
    scene.world = bpy.data.worlds.new("w")
    scene.world.color = (0.75, 0.75, 0.75)
    scene.render.resolution_x, scene.render.resolution_y = 160, 200
    acts = {a.name.split("|")[-1]: a for a in bpy.data.actions}
    for name in render_clips:
        act = acts.get(name)
        if not act:
            continue
        rig.animation_data.action = act
        f0, f1 = act.frame_range
        scene.frame_set(int(f0 + (f1 - f0) * POSE_AT.get(name, 0.5)))
        scene.render.filepath = str(render_dir / f"{name}.png")
        bpy.ops.render.render(write_still=True)
print("CHECKED", len(clips))
