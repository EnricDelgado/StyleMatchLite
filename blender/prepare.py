"""Blender (headless) script: turn any downloaded model into a clean FBX ready to rig.

blender -b --factory-startup -P prepare.py -- <input.glb|gltf|fbx|obj> <out.fbx> <preview.png> [extra_yaw_deg] [roll_deg]

- imports the model, bakes any existing rig at its REST pose and removes the rig + animation
- joins the meshes, applies transforms, scales to 1.8 m tall, feet on the ground, centred
- exports an FBX with embedded textures
- renders a front orthographic preview and writes <out>.json with the image->world mapping
"""

import json
import sys
from pathlib import Path

import bpy
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:]
src, out_fbx, out_png = argv[0], argv[1], argv[2]
extra_yaw = float(argv[3]) if len(argv) > 3 else 0.0  # e.g. 180 if the character ended up facing away
roll = float(argv[4]) if len(argv) > 4 else 0.0       # in the front view's plane: stands up a model lying on its side

bpy.ops.wm.read_factory_settings(use_empty=True)
ext = Path(src).suffix.lower()
if ext in (".glb", ".gltf"):
    bpy.ops.import_scene.gltf(filepath=src)
elif ext == ".fbx":
    bpy.ops.import_scene.fbx(filepath=src)
elif ext == ".obj":
    bpy.ops.wm.obj_import(filepath=src)
else:
    raise SystemExit(f"unsupported format {ext}")

scene = bpy.context.scene

# 1. Bake rigged meshes at rest pose, then drop armatures and animation.
for arm in [o for o in scene.objects if o.type == "ARMATURE"]:
    arm.data.pose_position = "REST"
bpy.context.view_layer.update()
for ob in [o for o in scene.objects if o.type == "MESH"]:
    bpy.context.view_layer.objects.active = ob
    for mod in list(ob.modifiers):
        if mod.type == "ARMATURE":
            with bpy.context.temp_override(object=ob, active_object=ob):
                bpy.ops.object.modifier_apply(modifier=mod.name)
    ob.shape_key_clear() if ob.data.shape_keys else None
    ob.vertex_groups.clear()
for ob in scene.objects:
    ob.animation_data_clear()

meshes = [o for o in scene.objects if o.type == "MESH"]
# Drop hidden helper meshes (collision proxies, bounds spheres, LOD copies) - they'd be rigged and skinned otherwise.
hidden = [o for o in meshes if o.hide_get() or o.hide_render or o.hide_viewport or not o.visible_get()]
for o in hidden:
    bpy.data.objects.remove(o, do_unlink=True)
meshes = [o for o in scene.objects if o.type == "MESH"]
if not meshes:
    raise SystemExit("no meshes in the file")
for ob in meshes:  # keep world transforms when unparenting
    mw = ob.matrix_world.copy()
    ob.parent = None
    ob.matrix_world = mw
for ob in [o for o in scene.objects if o.type != "MESH"]:
    bpy.data.objects.remove(ob, do_unlink=True)

# 2. Join and apply transforms.
bpy.ops.object.select_all(action="DESELECT")
for ob in meshes:
    ob.select_set(True)
bpy.context.view_layer.objects.active = meshes[0]
if len(meshes) > 1:
    bpy.ops.object.join()
body = bpy.context.view_layer.objects.active
body.name = "Character"
for o in [o for o in scene.objects if o is not body]:  # anything that didn't join
    bpy.data.objects.remove(o, do_unlink=True)
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

# Weld duplicate vertices. Flat-shaded/low-poly exports often store each face separately
# ("triangle soup"), which automatic skinning can't handle. UVs and shading survive (per-loop data).
import bmesh
bm = bmesh.new()
bm.from_mesh(body.data)
before = len(bm.verts)
dims = body.dimensions
bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=max(dims) * 1e-4)
welded = before - len(bm.verts)
bm.to_mesh(body.data)
bm.free()
body.data.update()

# 3. Orientation: a T/A-pose is widest across the arms, so turn that span to face the
#    camera (along X). Front vs back is checked afterwards from the preview.
import math
from mathutils import Matrix
def extent(axis):
    vals = [getattr(v.co, axis) for v in body.data.vertices]
    return max(vals) - min(vals)
yaw = 90.0 if extent("y") > extent("x") * 1.15 else 0.0
if yaw:
    body.data.transform(Matrix.Rotation(math.radians(yaw), 4, "Z"))
# Roll in the front view's plane (the camera looks along +Y): +90 brings a head at image-left to the top.
if roll:
    body.data.transform(Matrix.Rotation(math.radians(roll), 4, "Y"))
if extra_yaw:
    body.data.transform(Matrix.Rotation(math.radians(extra_yaw), 4, "Z"))
yaw += extra_yaw
body.data.update()

# 4. Normalise: 1.8 m tall, feet at z=0, centred on x/y.
pts = [body.matrix_world @ v.co for v in body.data.vertices]
mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
height = mx.z - mn.z
s = 1.8 / height if height > 0 else 1.0
centre = Vector(((mn.x + mx.x) / 2, (mn.y + mx.y) / 2, mn.z))
for v in body.data.vertices:
    v.co = (v.co - centre) * s
body.data.update()
w = (mx.x - mn.x) * s
d = (mx.y - mn.y) * s

# Textures packed inside a GLB have no file on disk, and the FBX exporter only embeds textures it can
# find as files: without this step every packed texture was silently dropped. Write each image out
# next to the FBX (as PNG, which FBX importers read) and point the image at that file.
# The FBX exporter also only understands textures wired into a Principled BSDF's Base Color. glTF
# "unlit" materials (texture -> Emission) and other custom node setups exported with no texture at all.
# So rebuild every material as a plain Principled BSDF fed by its main colour texture.
def main_colour_image(mat):
    """The colour (sRGB) image texture that most likely carries the albedo, else None."""
    texs = [n for n in mat.node_tree.nodes if n.type == "TEX_IMAGE" and n.image]
    colour = [n for n in texs if n.image.colorspace_settings.name not in ("Non-Color", "Linear", "Raw")]
    for n in colour:  # prefer one wired straight into a colour-ish socket
        if any(l.to_socket.name in ("Base Color", "Color") for l in n.outputs["Color"].links):
            return n.image
    return colour[0].image if colour else None


def flat_colour(mat):
    for n in mat.node_tree.nodes:
        if n.type == "BSDF_PRINCIPLED":
            return tuple(n.inputs["Base Color"].default_value)
        if n.type == "EMISSION":
            return tuple(n.inputs["Color"].default_value)
    return tuple(mat.diffuse_color)


rebuilt = 0
for mat in {s.material for s in body.material_slots if s.material}:
    if not mat.use_nodes or not mat.node_tree:
        continue
    img, colour = main_colour_image(mat), flat_colour(mat)
    # Transparency only if the original material really used the texture's alpha (glTF BLEND/MASK).
    # Don't go by mat.blend_method: since Blender 4.2 every material reports a non-opaque mode.
    uses_alpha = any(n.type == "TEX_IMAGE" and n.image == img and n.outputs["Alpha"].links
                     for n in mat.node_tree.nodes) if img else False
    principled = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if principled and img and any(l.from_node.type == "TEX_IMAGE" and l.from_node.image == img
                                  for l in principled.inputs["Base Color"].links):
        continue  # already in the shape the FBX exporter reads
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Roughness"].default_value = 0.8
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    if img:
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = img
        nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        if uses_alpha:
            nt.links.new(tex.outputs["Alpha"], bsdf.inputs["Alpha"])
        nt.nodes.active = tex
    else:
        bsdf.inputs["Base Color"].default_value = colour
    rebuilt += 1

tex_dir = Path(out_fbx).parent / "textures"
written = 0
for n, im in enumerate(bpy.data.images):
    if im.type != "IMAGE" or not im.has_data and not im.packed_file:
        continue
    try:
        dest = tex_dir / f"tex_{n:02d}.png"
        tex_dir.mkdir(parents=True, exist_ok=True)
        scene.render.image_settings.file_format = "PNG"
        im.save_render(str(dest), scene=scene)
        im.filepath = str(dest)
        written += 1
    except Exception as e:  # keep going: one bad image shouldn't lose the rest
        print("TEXTURE_SKIPPED", im.name, e)

bpy.ops.export_scene.fbx(
    filepath=out_fbx, use_selection=False, object_types={"MESH"},
    path_mode="COPY", embed_textures=True, add_leaf_bones=False, bake_anim=False,
)

# 5. Front orthographic preview (camera looks along +Y, i.e. at the character's front
#    for glTF-imported models, which face -Y in Blender).
size = max(1.8, w) * 1.1
cam_data = bpy.data.cameras.new("cam")
cam_data.type = "ORTHO"
cam_data.ortho_scale = size
cam = bpy.data.objects.new("cam", cam_data)
scene.collection.objects.link(cam)
cam.location = (0, -10, 0.9)
cam.rotation_euler = (1.5707963, 0, 0)
scene.camera = cam
scene.render.engine = "BLENDER_WORKBENCH"
scene.display.shading.light = "STUDIO"
scene.display.shading.color_type = "TEXTURE"
scene.render.resolution_x = scene.render.resolution_y = 768
scene.render.film_transparent = False
scene.render.filepath = out_png
bpy.ops.render.render(write_still=True)

# The other three sides (smaller), so front vs back can be judged from every angle: a model with its face
# on the far side looks like a plain back in the front view.
views = {}
scene.render.resolution_x = scene.render.resolution_y = 384
for name, loc, rz in (("right", (10, 0, 0.9), 1.5707963), ("back", (0, 10, 0.9), 3.1415927),
                      ("left", (-10, 0, 0.9), -1.5707963)):
    cam.location, cam.rotation_euler = loc, (1.5707963, 0, rz)
    path = str(Path(out_png).with_name(Path(out_png).stem + f"_{name}.png"))
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    views[name] = path

# Toe cue: feet stick out further in front of the leg than behind it. front_reach/back_reach are how far
# the floor-level vertices reach towards the camera (-Y) and away (+Y) from the shins' centre.
pts = [body.matrix_world @ v.co for v in body.data.vertices]
feet = [q.y for q in pts if q.z < 0.06 * 1.8]
shins = sorted(q.y for q in pts if 0.12 * 1.8 < q.z < 0.25 * 1.8)
mid = (shins[0] + shins[-1]) / 2 if shins else 0.0
toe_cue = {"front_reach": round(mid - min(feet), 4), "back_reach": round(max(feet) - mid, 4)} if feet else {}

meta = {
    "height_m": 1.8, "yaw_applied_deg": yaw, "roll_applied_deg": roll, "textures_written": written, "materials_rebuilt": rebuilt, "welded_vertices": welded, "hidden_meshes_removed": len(hidden), "width_m": w, "depth_m": d, "faces": len(body.data.polygons),
    # pixel (px, py) in the 768x768 preview -> world (x, z): x = (px/768 - 0.5) * size, z = 0.9 + (0.5 - py/768) * size
    "preview": {"size_px": 768, "ortho_m": size, "centre_z_m": 0.9},
    "views": views, "toe_cue": toe_cue,
}
Path(out_fbx).with_suffix(".json").write_text(json.dumps(meta, indent=2))
print("PREPARED", json.dumps(meta))
