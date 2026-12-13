"""Blender (headless) script: how well each bone joint of a rigged GLB sits inside the mesh.

blender -b --factory-startup -P tests/bone_centre.py -- <skinned.glb> <out.json> [--render <dir>]

At the rest pose, for every deform bone's head (the joint): whether it's inside the mesh, and how far it is,
front to back, from the middle of the piece of mesh it's in (or nearest to). A joint at the back of the arm
or behind the neck shows up as a large "off_cm" or "inside": false. --render writes close-ups (front and side
of the head and neck, each hand from above and from the thumb side) with the bones drawn as lines.
"""

import json
import sys
from pathlib import Path

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "blender"))   # the app's blender/ folder
import fit_joints  # noqa: E402

argv = sys.argv[sys.argv.index("--") + 1:]
glb, out_json = argv[0], argv[1]
render_dir = Path(argv[argv.index("--render") + 1]) if "--render" in argv else None

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=glb)
scene = bpy.context.scene
rig = next(o for o in scene.objects if o.type == "ARMATURE")
rig.data.pose_position = "REST"
meshes = [o for o in scene.objects if o.type == "MESH" and any(m.type == "ARMATURE" for m in o.modifiers)]
for o in scene.objects:
    if o.type == "MESH" and o not in meshes:
        bpy.data.objects.remove(o, do_unlink=True)
bpy.context.view_layer.update()
dg = bpy.context.evaluated_depsgraph_get()
bvhs = [BVHTree.FromObject(o, dg) for o in meshes]
bvh = bvhs[0] if len(bvhs) == 1 else None
if bvh is None:   # several skinned meshes: join copies for the measurement
    import bmesh
    bm = bmesh.new()
    for o in meshes:
        me = o.evaluated_get(dg).to_mesh()
        me.transform(o.matrix_world)
        bm.from_mesh(me)
        o.evaluated_get(dg).to_mesh_clear()
    bvh = BVHTree.FromBMesh(bm)
    bm.free()
else:
    # BVHTree.FromObject is in the object's local space; GLB meshes sit at the origin, but be exact.
    mw = meshes[0].matrix_world
    if mw != mw.Identity(4):
        me = meshes[0].evaluated_get(dg).to_mesh()
        me.transform(mw)
        import bmesh
        bm = bmesh.new(); bm.from_mesh(me); bvh = BVHTree.FromBMesh(bm); bm.free()

ys = [(o.matrix_world @ v.co).y for o in meshes for v in o.data.vertices]
y0, y1 = min(ys) - 0.02, max(ys) + 0.02
out = {}
for b in rig.data.bones:
    if not b.use_deform:
        continue
    p = rig.matrix_world @ b.head_local
    regions = fit_joints.regions_y(bvh, p.x, p.z, y0, y1)
    inside = fit_joints.inside(bvh, p)
    near = min(regions, key=lambda r: 0 if r["a"] <= p.y <= r["b"] else min(abs(r["a"] - p.y), abs(r["b"] - p.y)),
               default=None)
    out[b.name] = {"inside": inside, "off_cm": round((p.y - near["y"]) * 100, 1) if near else None,
                   "half_thick_cm": round((near["b"] - near["a"]) * 50, 1) if near else None}
bad = {k: v for k, v in out.items() if not v["inside"] or (v["off_cm"] is not None and v["half_thick_cm"]
                                                           and abs(v["off_cm"]) > 0.5 * v["half_thick_cm"])}
Path(out_json).write_text(json.dumps({"bones": out, "off_centre": sorted(bad)}, indent=1))
print("BONES", len(out), "OFF", sorted(bad))

if render_dir:
    render_dir.mkdir(parents=True, exist_ok=True)
    # Bones as thin tubes, drawn over the (half-transparent) mesh.
    import bmesh
    from mathutils import Matrix
    bm = bmesh.new()
    for b in rig.data.bones:
        if not b.use_deform:
            continue
        h, t = rig.matrix_world @ b.head_local, rig.matrix_world @ b.tail_local
        d = t - h
        if d.length < 1e-5:
            continue
        r = max(0.0015, min(0.006, d.length * 0.06))
        res = bmesh.ops.create_cone(bm, cap_ends=True, segments=8, radius1=r * 1.6, radius2=r * 0.6, depth=d.length)
        rot = d.normalized().to_track_quat("Z", "Y").to_matrix().to_4x4()
        bmesh.ops.transform(bm, matrix=Matrix.Translation((h + t) / 2) @ rot, verts=res["verts"])
    bones_me = bpy.data.meshes.new("bones")
    bm.to_mesh(bones_me)
    bm.free()
    bones_ob = bpy.data.objects.new("bones", bones_me)
    scene.collection.objects.link(bones_ob)
    mat = bpy.data.materials.new("bone")
    mat.diffuse_color = (1.0, 0.1, 0.4, 1.0)
    bones_ob.data.materials.append(mat)
    bones_ob.show_in_front = True
    for o in meshes:
        o.show_transparent = True
    scene.render.engine = "BLENDER_WORKBENCH"
    sh = scene.display.shading
    sh.light, sh.color_type, sh.show_xray, sh.xray_alpha = "STUDIO", "MATERIAL", True, 0.55
    for o in meshes:
        for m in o.data.materials:
            if m:
                m.diffuse_color = (0.75, 0.75, 0.78, 1.0)
    scene.world = bpy.data.worlds.new("w")
    scene.world.color = (0.12, 0.12, 0.14)
    scene.render.resolution_x = scene.render.resolution_y = 420
    cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
    scene.collection.objects.link(cam)
    cam.data.type = "ORTHO"
    scene.camera = cam

    def shot(name, centre, view, up, size):
        view, up = view.normalized(), up.normalized()
        right = up.cross(view).normalized()
        up = view.cross(right)
        cam.data.ortho_scale = size
        cam.location = centre + view * 5
        cam.rotation_euler = Matrix((right, up, view)).transposed().to_euler()
        scene.render.filepath = str(render_dir / f"{name}.png")
        bpy.ops.render.render(write_still=True)

    bones = {b.name: b for b in rig.data.bones}

    def find(*names):
        return next((rig.matrix_world @ bones[n].head_local for n in names if n in bones), None)
    head = find("head.x", "head", "Head", "DEF-spine.006")
    neck = find("neck.x", "neck", "Neck", "DEF-spine.004")
    if head and neck:
        c = (head + neck) / 2
        s = max(0.25, (head - neck).length * 4)
        shot("neck_front", c, Vector((0, -1, 0)), Vector((0, 0, 1)), s)
        shot("neck_side", c, Vector((1, 0, 0)), Vector((0, 0, 1)), s)
    for side, names in (("L", ("hand.l", "hand_l", "LeftHand", "DEF-hand.L")), ("R", ("hand.r", "hand_r", "RightHand", "DEF-hand.R"))):
        hand = find(*names)
        fore = find(*[n.replace("hand", "forearm").replace("Hand", "ForeArm") for n in names],
                    "forearm_stretch." + side.lower(), "forearm_twist." + side.lower())
        if hand is None or fore is None:
            continue
        arm = (hand - fore).normalized()
        L = (hand - fore).length
        c = hand + arm * 0.35 * L
        top = arm.cross(Vector((0, 1, 0)))
        if top.z < 0:
            top = -top
        shot(f"hand{side}_top", c, top, top.cross(arm), 1.1 * L)   # fingers to the right
        shot(f"hand{side}_front", c, Vector((0, -1, 0)), top, 1.1 * L)
        shot(f"arm{side}_top", (hand + fore) / 2, Vector((0, 0, 1)), Vector((0, 1, 0)), (hand - fore).length * 2.6)
