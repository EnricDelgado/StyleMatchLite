"""Blender (headless) script: two close-ups of the character's left hand, square to the palm (from the back of the
hand) and from the thumb's side, for Claude (and the Fix fingers editor) to mark the finger joints
(rigmarkers.locate_fingers).

blender -b --factory-startup -P hand_view.py -- <character.fbx> <markers.json> <out.png>

The first camera looks straight at the back of the hand (along the palm's normal), the second at the thumb's side;
in both the fingers point to the image's right. Writes
<out>.json with the pixel -> world mapping: a pixel (u, v) is the world point
centre + right * (u / size - 0.5) * scale + up * (0.5 - v / size) * scale, seen along -view.
"""

import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).parent))
import fit_joints  # noqa: E402

argv = sys.argv[sys.argv.index("--") + 1:]
src, markers_path, out_png = argv[0], argv[1], argv[2]
SIZE = 640

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.fbx(filepath=src)
scene = bpy.context.scene
body = next(o for o in scene.objects if o.type == "MESH")
j = fit_joints.fit(body, fit_joints.load_markers(markers_path))

wrist, elbow = j["hand.L"], j["forearm.L"]
arm = (wrist - elbow).normalized()
view = arm.cross(Vector((0, 1, 0))).normalized()     # perpendicular to the arm, in the body's front plane
if view.z < 0:
    view = -view                                      # from above (the back of a palm-down hand)
right = (arm - view * arm.dot(view)).normalized()     # fingers point right
up = view.cross(right).normalized()                   # right x up = towards the camera

# The hand alone: from the vertices around the wrist, spread along the mesh but only past the wrist and
# within ~1.6 forearm lengths, so a hand hanging by the thigh (A-pose) doesn't pull the leg into the picture.
# Everything else is deleted before rendering.
reach = 1.6 * (wrist - elbow).length
mw = body.matrix_world
pts = [mw @ v.co for v in body.data.vertices]
ok = [(p - wrist).dot(arm) > -0.05 * reach and (p - wrist).length < reach for p in pts]
near = sorted(range(len(pts)), key=lambda i: (pts[i] - wrist).length)
keep = set(i for i in near[:200] if ok[i] and (pts[i] - wrist).length < 0.35 * reach)
if not keep:
    raise SystemExit("HAND_FAILED no hand vertices found at the wrist")
links = {}
for e in body.data.edges:
    a, b = e.vertices
    links.setdefault(a, []).append(b)
    links.setdefault(b, []).append(a)
todo = list(keep)
while todo:
    i = todo.pop()
    for k in links.get(i, ()):
        if k not in keep and ok[k]:
            keep.add(k)
            todo.append(k)
# Vertices at the same spot (split normals) count as connected: add any coincident with a kept one.
grid = {}
for i in keep:
    grid[tuple(round(c, 5) for c in pts[i])] = True
keep |= {i for i in range(len(pts)) if ok[i] and tuple(round(c, 5) for c in pts[i]) in grid}
# Fingers made of separate pieces (jointed mannequins, separate nails or rings) aren't joined to the palm by
# edges: add pieces within ~2 cm of what's kept, a few times over (the thigh beside an A-pose hand is further).
from mathutils.kdtree import KDTree  # noqa: E402
gap = 0.04 * reach
for _ in range(8):
    tree = KDTree(len(keep))
    for k, i in enumerate(keep):
        tree.insert(pts[i], k)
    tree.balance()
    new = {i for i in range(len(pts)) if ok[i] and i not in keep and tree.find(pts[i])[2] < gap}
    if not new:
        break
    todo = list(new)
    keep |= new
    while todo:
        i = todo.pop()
        for k in links.get(i, ()):
            if k not in keep and ok[k]:
                keep.add(k)
                todo.append(k)
import bmesh  # noqa: E402
bm = bmesh.new()
bm.from_mesh(body.data)
bm.verts.ensure_lookup_table()
bmesh.ops.delete(bm, geom=[v for v in bm.verts if v.index not in keep], context="VERTS")
bm.to_mesh(body.data)
bm.free()
hand = [pts[i] for i in keep]

scene.render.engine = "BLENDER_WORKBENCH"
scene.display.shading.light = "STUDIO"
scene.display.shading.color_type = "TEXTURE"
scene.display.shading.show_cavity = True
scene.world = bpy.data.worlds.new("w")
scene.world.color = (0.85, 0.85, 0.85)
scene.render.resolution_x = scene.render.resolution_y = SIZE
scene.render.film_transparent = False
cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
scene.collection.objects.link(cam)
cam.data.type = "ORTHO"
cam.data.clip_start, cam.data.clip_end = 0.01, 100
scene.camera = cam
from mathutils import Matrix  # noqa: E402


def shoot(path, view, right, up):
    """Render the hand looking along -view, `right`/`up` as the image axes; returns the pixel mapping."""
    us = [(p - wrist).dot(right) for p in hand]
    vs = [(p - wrist).dot(up) for p in hand]
    scale = max(max(us) - min(us), max(vs) - min(vs)) * 1.15
    centre = wrist + right * (max(us) + min(us)) / 2 + up * (max(vs) + min(vs)) / 2
    cam.data.ortho_scale = scale
    cam.location = centre + view * 5
    cam.rotation_euler = Matrix((right, up, view)).transposed().to_euler()
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    wpx = [(wrist - centre).dot(right) / scale * SIZE + SIZE / 2, SIZE / 2 - (wrist - centre).dot(up) / scale * SIZE]
    return {"size_px": SIZE, "scale_m": scale, "centre": list(centre), "right": list(right), "up": list(up),
            "view": list(view), "wrist_px": wpx}


# Square to the palm: the camera above looked along the arm's perpendicular, which sees a hand turned on the
# wrist (most A-poses, many T-poses) at a slant, fingers foreshortened and overlapping. The hand's flattest
# direction (the smallest spread of its vertices past the wrist) is the palm's normal; look along it, from the back
# of the hand, with the fingers (wrist -> middle of the hand) pointing right. A fist or a blob has no clear flat
# direction: then keep the arm-based view.
import numpy as np  # noqa: E402
past = np.array([tuple(p) for p in hand if (p - wrist).dot(arm) > 0])
how = "arm"
if len(past) > 50:
    c = past.mean(axis=0)
    vals, vecs = np.linalg.eigh(np.cov((past - c).T))
    if vals[0] < 0.45 * vals[1]:
        n = Vector(vecs[:, 0]).normalized()
        if n.dot(view) < 0:
            n = -n
        f = Vector(c) - wrist
        f = (f - n * f.dot(n))
        if f.length > 1e-6:
            view, right = n, f.normalized()
            up = view.cross(right).normalized()
            how = "palm"
# A: the back of the hand (the fingers; the thumb's side is at the bottom). B: from the thumb's side, fingers still
# pointing right and the back of the hand up: the thumb (which an A-pose hand often hides under the palm in A) and
# how far each finger bends.
back = shoot(out_png, view, right, up)
front_png = str(Path(out_png).with_name(Path(out_png).stem + "_front.png"))
front = shoot(front_png, -up, right, view)
Path(out_png).with_suffix(".json").write_text(json.dumps({"side": "L", "back": back, "front": front,
                                                          "front_png": front_png}, indent=1))
print("HAND_VIEW", out_png, how, round(math.degrees(math.acos(max(-1, min(1, view.z)))), 1), "deg from vertical")
