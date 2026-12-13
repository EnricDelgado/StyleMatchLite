"""Blender (headless) script: add StyleMatch's built-in animation clips to a rigged character.

blender -b --factory-startup -P clips.py -- <skinned.glb> <out.glb> [--clips idle,walk,...] [--library anims.glb]

With --library (an animation pack on a humanoid skeleton, e.g. Quaternius' CC0 Universal Animation
Library), clips are real hand-made animations retargeted onto the character: every bone copies the
source bone's world direction and twist (corrected for T- vs A-pose), legs are solved with IK so the
feet land where the source's feet land (scaled to leg length), and the hips move like the source's.
Without it, or for clips the pack doesn't have, the procedural clips below are used.

Works on any humanoid skeleton it recognises (rig_blender.py's Rigify skeleton, the common
"Hips / LeftArm / LeftUpLeg" naming of downloaded rigs, Rigify DEF bones, Unreal-mannequin names, or
a guess from the bone names), in T-pose or A-pose, whatever the bone rolls. Clips are
written in body terms (swing a limb forward, lower an arm sideways, drop the hips) and converted per
bone from its rest orientation, so one clip means the same motion on every character, scaled to its
leg length. Loops are in place (no root travel), as game engines expect.

Writes <out.glb>: the skinned mesh(es) + skeleton + one named animation per clip, and <out>.json.
"""

import json
import math
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector

argv = sys.argv[sys.argv.index("--") + 1:]
src, out_glb = argv[0], argv[1]
wanted = argv[argv.index("--clips") + 1].split(",") if "--clips" in argv else ["idle", "walk", "run", "jump", "wave"]
library = argv[argv.index("--library") + 1] if "--library" in argv else None
# --keep-own: the model came with its own rig. Keep its skeleton, weights and animations, and only add the
# library clips it doesn't already have (retargeted onto its skeleton).
keep_own = "--keep-own" in argv
# --held <held.json>: an object held in a hand ({"side": "L"|"R", "box_m": [x0, z0, x1, z1]}) to bind to it.
held = json.loads(Path(argv[argv.index("--held") + 1]).read_text()) if "--held" in argv else None
FPS = 30

# ---- skeletons ------------------------------------------------------------------------------------
ROLES = ["hips", "spine", "spine2", "chest", "neck", "head",
         "shoulder", "upper_arm", "forearm", "hand", "thigh", "shin", "foot", "toe"]
SIDED = {"shoulder", "upper_arm", "forearm", "hand", "thigh", "shin", "foot", "toe"}
NAMES = {
    "rigify": dict(hips="spine", spine="spine.001", spine2="spine.002", chest="spine.003", neck="spine.004",
                   head="spine.005", shoulder="shoulder.{S}", upper_arm="upper_arm.{S}", forearm="forearm.{S}",
                   hand="hand.{S}", thigh="thigh.{S}", shin="shin.{S}", foot="foot.{S}", toe="toe.{S}"),
    "standard": dict(hips="Hips", spine="Spine", spine2="Spine1", chest="Spine2", neck="Neck", head="Head",
                   shoulder="{Side}Shoulder", upper_arm="{Side}Arm", forearm="{Side}ForeArm", hand="{Side}Hand",
                   thigh="{Side}UpLeg", shin="{Side}Leg", foot="{Side}Foot", toe="{Side}ToeBase"),
    "rigify_def": dict(hips="DEF-hips", spine="DEF-spine.001", spine2="DEF-spine.002", chest="DEF-spine.003",
                       neck="DEF-neck", head="DEF-head", shoulder="DEF-shoulder.{S}", upper_arm="DEF-upper_arm.{S}",
                       forearm="DEF-forearm.{S}", hand="DEF-hand.{S}", thigh="DEF-thigh.{S}", shin="DEF-shin.{S}",
                       foot="DEF-foot.{S}", toe="DEF-toe.{S}"),
    "ue": dict(hips="pelvis", spine="spine_01", spine2="spine_02", chest="spine_03", neck="neck_01", head="Head",
               shoulder="clavicle_{s}", upper_arm="upperarm_{s}", forearm="lowerarm_{s}", hand="hand_{s}",
               thigh="thigh_{s}", shin="calf_{s}", foot="foot_{s}", toe="ball_{s}"),
}

# Fingers (3 joints each), when both the character and the animation library have them: rig_blender.py's
# finger bones (Rigify metarig names), the common naming, Rigify DEF and Unreal-mannequin names (the library).
# Copied like the limbs.
FINGERS = ["thumb", "index", "middle", "ring", "pinky"]
FINGER_ROLES = [f"{f}{n}" for f in FINGERS for n in (1, 2, 3)]
ROLES += FINGER_ROLES
SIDED |= set(FINGER_ROLES)
for f in FINGERS:
    for n in (1, 2, 3):
        NAMES["rigify"][f"{f}{n}"] = (f"thumb.0{n}.{{S}}" if f == "thumb" else f"f_{f}.0{n}.{{S}}")
        NAMES["ue"][f"{f}{n}"] = f"{f}_0{n}_{{s}}"
        NAMES["standard"][f"{f}{n}"] = f"{{Side}}Hand{f.title()}{n}"
        NAMES["rigify_def"][f"{f}{n}"] = (f"DEF-thumb.0{n}.{{S}}" if f == "thumb" else f"DEF-f_{f}.0{n}.{{S}}")

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.context.scene.render.fps = FPS   # before any import, so imported animations keep their frame counts
bpy.ops.import_scene.gltf(filepath=src)
scene = bpy.context.scene
rig = next(o for o in scene.objects if o.type == "ARMATURE")
# Keep only meshes skinned to the rig (exporters sometimes add helper meshes).
for o in [o for o in scene.objects if o.type == "MESH"]:
    if not o.vertex_groups or not any(m.type == "ARMATURE" and m.object == rig for m in o.modifiers):
        bpy.data.objects.remove(o, do_unlink=True)
own_actions = []
if keep_own:
    own_actions = [a for a in bpy.data.actions]
    for a in own_actions:
        a.use_fake_user = True
    if rig.animation_data:
        for t in list(rig.animation_data.nla_tracks):
            rig.animation_data.nla_tracks.remove(t)
        rig.animation_data.action = None
else:
    for a in list(bpy.data.actions):
        bpy.data.actions.remove(a)


def clean_name(n):
    return n.split("|")[-1]


def norm(n):
    return "".join(ch for ch in clean_name(n).lower() if ch.isalnum())


OWN = {norm(a.name) for a in own_actions}


def bone_name(pattern, side):
    return pattern.format(S=side, s=side.lower(), Side="Left" if side == "L" else "Right")


def short(n):  # "rig:LeftArm" -> "LeftArm"
    return n.split(":")[-1]


import re  # noqa: E402

SKIP = ("twist", "roll", "ik", "pole", "ctrl", "target", "end", "leaf", "helper", "nub", "tip", "socket",
        "index", "middle", "ring", "pinky", "thumb", "finger", "eye", "jaw", "brow", "lip", "tongue", "breast")
ROLE_WORDS = [  # role, words (first matching role wins; order matters)
    ("forearm", ("forearm", "lowerarm", "elbow")),
    ("shoulder", ("clavicle", "shoulder", "collar")),
    ("upper_arm", ("upperarm", "uparm", "arm")),
    ("hand", ("hand", "wrist")),
    ("thigh", ("thigh", "upleg", "upperleg")),
    ("shin", ("calf", "shin", "lowerleg", "knee", "leg")),
    ("foot", ("foot", "ankle")),
    ("toe", ("toe", "ball")),
]


def fuzzy_roles(rig):
    """Role -> bone name for rigs with unknown naming, from common words and left/right markers."""
    found = {}
    def depth(b):
        return len(b.parent_recursive)
    for b in sorted(rig.data.bones, key=depth):
        raw = b.name.split(":")[-1]
        n = raw.lower()
        for pre in ("def-", "def_", "b_", "bip01 ", "bip001 "):
            n = n.replace(pre, "")
        if any(k in n for k in SKIP):
            continue
        side = None
        if re.search(r"(^|[^a-z])(l|left)([^a-z]|$)", n) or "left" in n:
            side = "L"
        elif re.search(r"(^|[^a-z])(r|right)([^a-z]|$)", n) or "right" in n:
            side = "R"
        word = re.sub(r"(left|right)", "", n)
        word = re.sub(r"(^|[^a-z])[lr]([^a-z]|$)", " ", word)
        word = re.sub(r"[^a-z]", "", word)
        if side:
            for role, words in ROLE_WORDS:
                if any(w in word for w in words) and (role, side) not in found:
                    found[(role, side)] = b.name
                    break
        else:
            if any(w in word for w in ("pelvis", "hips", "hip")) and ("hips", None) not in found:
                found[("hips", None)] = b.name
            elif "neck" in word and ("neck", None) not in found:
                found[("neck", None)] = b.name
            elif word.startswith("head") and ("head", None) not in found:
                found[("head", None)] = b.name
            elif any(w in word for w in ("spine", "chest", "torso", "abdomen")):
                found.setdefault("spines", []).append(b.name)
    spines = found.pop("spines", [])
    if spines:
        found[("spine", None)] = spines[0]
        if len(spines) >= 3:
            found[("spine2", None)] = spines[1]
        found[("chest", None)] = spines[-1] if len(spines) > 1 else spines[0]
    return found


present = {short(b.name): b.name for b in rig.data.bones}
kind = next((k for k, t in NAMES.items()
             if all(bone_name(t[r], "L") in present for r in ("hips", "upper_arm", "thigh", "shin"))), None)
ROLE_NAMES = {}
if kind:
    for r in ROLES:
        for side in (("L", "R") if r in SIDED else (None,)):
            n = present.get(bone_name(NAMES[kind][r], side or "L")) if r in NAMES[kind] else None
            if n:
                ROLE_NAMES[(r, side)] = n
else:
    ROLE_NAMES = fuzzy_roles(rig)
    if all(k in ROLE_NAMES for k in (("hips", None), ("upper_arm", "L"), ("upper_arm", "R"), ("thigh", "L"),
                                     ("thigh", "R"), ("shin", "L"), ("shin", "R"))):
        kind = "fuzzy"
if kind is None:
    if keep_own and own_actions:
        # Not a humanoid we can drive (an animal, a prop): ship its own animations only.
        for a in own_actions:
            tr = rig.animation_data_create().nla_tracks.new()
            tr.name = clean_name(a.name)
            tr.strips.new(tr.name, int(a.frame_range[0]), a)
        scene.render.fps = FPS
        bpy.ops.export_scene.gltf(filepath=out_glb, export_format="GLB", export_animations=True,
                                  export_animation_mode="NLA_TRACKS", export_skins=True, export_yup=True,
                                  export_force_sampling=True)
        rep_ = {"skeleton": "own (not humanoid)", "clips": [clean_name(a.name) for a in own_actions],
                "source": {clean_name(a.name): "own" for a in own_actions}}
        Path(out_glb).with_suffix(".json").write_text(json.dumps(rep_, indent=1))
        print("CLIPS", json.dumps(rep_))
        raise SystemExit(0)
    raise SystemExit("CLIPS_FAILED unknown skeleton: " + ", ".join(sorted(present)[:40]))

BONES = {k: rig.pose.bones[n] for k, n in ROLE_NAMES.items()}  # (role, side) -> pose bone

W = rig.matrix_world.to_3x3()
REST = {k: (W @ pb.bone.matrix_local.to_3x3()).normalized() for k, pb in BONES.items()}  # world rest frames


NEXT = {"hips": "spine", "spine": "spine2", "spine2": "chest", "chest": "neck", "neck": "head",
        "shoulder": "upper_arm", "upper_arm": "forearm", "forearm": "hand", "thigh": "shin", "shin": "foot",
        "foot": "toe", **{f"{f}{n}": f"{f}{n + 1}" for f in FINGERS for n in (1, 2)}}


def rest_dir(key):
    """Rest direction of a limb segment: towards the next joint in the chain. Joint positions are exact
    in any file; bone tails are not (glTF has no tails, importers guess them)."""
    pb = BONES[key]
    nxt = (NEXT.get(key[0]), key[1] if NEXT.get(key[0]) in SIDED else None)
    if nxt in BONES:
        d = W @ (BONES[nxt].bone.head_local - pb.bone.head_local)
        if d.length > 1e-4:
            return d.normalized()
    return (W @ (pb.bone.tail_local - pb.bone.head_local)).normalized()


# Which way is forward? Toes point forward from the ankle (glTF characters face -Y in Blender).
toe_y = rest_dir(("foot", "L")).y if ("foot", "L") in BONES else -1.0
FWD = Vector((0, -1, 0)) if toe_y <= 0 else Vector((0, 1, 0))
UP = Vector((0, 0, 1))
LEFT = UP.cross(FWD) * -1  # character's left
LEFT = LEFT if (W @ BONES[("thigh", "L")].bone.head_local).dot(LEFT) > 0 else -LEFT

def pos(key):
    """Rest world position of a joint (bone head)."""
    return rig.matrix_world @ BONES[key].bone.head_local


HIP0 = {s: pos(("thigh", s)) for s in "LR"}
ANKLE0 = {s: pos(("foot", s)) if ("foot", s) in BONES else pos(("shin", s)) for s in "LR"}
BALL0 = {s: pos(("toe", s)) if ("toe", s) in BONES else ANKLE0[s] + FWD * 0.1 for s in "LR"}
leg = sum((HIP0[s].z - ANKLE0[s].z) for s in "LR") / 2  # hip joint height above the ankle
# A skeleton we can't drive: legs not standing (a model's own rig lying on its side) or thigh/shin bones that
# overlap (a name match that picked the wrong bones). Say so; animate.py then rigs the model from scratch.
_seg_len = min(min((pos(("shin", s)) - HIP0[s]).length, (ANKLE0[s] - pos(("shin", s))).length) for s in "LR")
if leg <= 1e-3 or _seg_len <= 0.05 * abs(leg):
    raise SystemExit(f"CLIPS_FAILED the skeleton's legs aren't standing upright or their bones overlap "
                     f"(hip height above ankle {leg:.3f}, shortest leg bone {_seg_len:.3f})")
GROUND = 0.0  # prepare.py stands every character on z = 0


def arm_drop(side):
    """Degrees the upper arm already hangs below horizontal at rest (T-pose 0, A-pose ~30-55)."""
    d = rest_dir(("upper_arm", side))
    return math.degrees(math.asin(max(-1.0, min(1.0, -d.dot(UP)))))


# ---- weights: stop hands dragging hip props (and thighs dragging fingers) ------------------------
sys.path.insert(0, str(Path(__file__).parent))
import clean_weights  # noqa: E402


def _subtree(pb):
    return {pb.name} | {c.name for c in pb.bone.children_recursive}


def _seg(b):
    """A deform bone as a segment: to the next role joint, else to its nearest child, else its tail."""
    key = next((k for k, v in BONES.items() if v.bone.name == b.name), None)
    head = rig.matrix_world @ b.head_local
    if key:
        nxt = (NEXT.get(key[0]), key[1] if NEXT.get(key[0]) in SIDED else None)
        if nxt in BONES:
            return head, pos(nxt)
    if b.children:
        c = min(b.children, key=lambda c: (c.head_local - b.head_local).length)
        if (c.head_local - b.head_local).length > 1e-4:
            return head, rig.matrix_world @ c.head_local
    return head, rig.matrix_world @ b.tail_local


weight_stats = {}
if not keep_own and ("upper_arm", "L") in BONES and ("thigh", "L") in BONES:
    arm_set = {s: _subtree(BONES[("upper_arm", s)]) for s in "LR"}
    fore = {s: _subtree(BONES[("forearm", s)]) if ("forearm", s) in BONES else set() for s in "LR"}
    upper = {s: arm_set[s] - fore[s] for s in "LR"}
    legs_set = _subtree(BONES[("thigh", "L")]) | _subtree(BONES[("thigh", "R")])
    armpit = {}
    for s in "LR":
        sh = pos(("upper_arm", s))
        el = pos(("forearm", s)) if ("forearm", s) in BONES else sh
        armpit[s] = sh.z - 0.35 * (sh - el).length
    segs = {b.name: _seg(b) for b in rig.data.bones if b.use_deform}
    head_bones = {BONES[k].bone.name for k in (("neck", None), ("head", None)) if k in BONES}
    if ("head", None) in BONES:
        head_bones |= _subtree(BONES[("head", None)])
    collar_bones = {BONES[("shoulder", s)].bone.name for s in "LR" if ("shoulder", s) in BONES}
    for mesh in [o for o in scene.objects if o.type == "MESH"]:
        st = clean_weights.clean(rig, mesh, segs, arm_set, upper, legs_set, armpit, head_bones, collar_bones)
        for k, v in st.items():
            weight_stats[k] = weight_stats.get(k, 0) + v
    if held and ("hand", held["side"]) in BONES:
        hand_bone = BONES[("hand", held["side"])].bone.name
        weight_stats["held_object"] = sum(
            clean_weights.hold(mesh, segs, hand_bone, arm_set[held["side"]], held["box_m"])
            for mesh in [o for o in scene.objects if o.type == "MESH"])


# ---- pose building ----------------------------------------------------------------------------------
def smooth(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


def lerp(a, b, u):
    return a + (b - a) * u


def rot_to(a, b):
    """Smallest rotation taking direction a to direction b, as a 3x3 matrix."""
    return a.rotation_difference(b).to_matrix()


class Pose:
    """Rotations are world-frame deltas from rest, carried by the parent (what each bone does as if its
    parent hadn't moved). Leg IK writes thigh/shin/foot/toe directly."""

    def __init__(self):
        self.rot = {}
        self.hips = Vector((0, 0, 0))

    def R(self, key):
        return self.rot.get(key, Matrix.Identity(3))

    def _apply(self, key, axis, deg):
        if key not in BONES or abs(deg) < 1e-6 or axis.length < 1e-6:
            return
        self.rot[key] = Matrix.Rotation(math.radians(deg), 3, axis.normalized()) @ self.R(key)

    def _dir(self, key):
        return self.R(key) @ rest_dir(key)

    def D(self, key):
        """World delta of a bone from rest: its parents' rotations and its own."""
        m, k = Matrix.Identity(3), key
        while k is not None:
            m = self.R(k) @ m
            k = PARENT.get(k)
        return m

    def swing(self, role, side, deg):
        """Swing the bone's tip forward (+) / back (-)."""
        key = (role, side)
        if key in BONES:
            self._apply(key, self._dir(key).cross(FWD), deg)

    def lower(self, side, role, deg):
        """Swing a sideways limb down (+) / up (-) in the body's front plane."""
        key = (role, side)
        if key in BONES:
            d = self._dir(key)
            self._apply(key, d.cross(-UP) if abs(d.dot(UP)) < 0.98 else FWD, deg)

    def lean(self, role, deg):            # bend forward (+): rotate "up" towards "forward"
        self._apply((role, None), UP.cross(FWD), deg)

    def tilt(self, role, deg):            # bend sideways, top towards the character's left (+)
        self._apply((role, None), UP.cross(LEFT), deg)

    def turn(self, role, deg):            # yaw towards the character's left (+)
        self._apply((role, None), UP, deg)

    # -- legs ----------------------------------------------------------------------------------------
    def foot(self, side, offset=0.0, lift=0.0, heel_up=0.0, toe_up=0.0, side_off=0.0):
        """Place a foot: `offset` metres forward of its rest spot, `lift` up, rolled onto the ball
        (heel_up degrees, toes stay flat) or onto the heel (toe_up degrees). Solves the leg with IK."""
        self.leg_ik(side, *foot_target(side, offset, lift, heel_up, toe_up, side_off))

    def leg_ik(self, side, target, tilt=0.0, toe_tilt=0.0):
        self._leg_ik(side, target, tilt, toe_tilt)

    def leg_ik_pole(self, side, target, pole, D_foot, D_toe, acc):
        """Leg IK with the knee bending towards `pole`; foot and toe then take their world
        orientation (deltas from rest) from the library. `acc` holds world deltas of the chain."""
        th, sh, ft, to, hp = ("thigh", side), ("shin", side), ("foot", side), ("toe", side), ("hips", None)
        Dh = acc.get(PARENT[th], Matrix.Identity(3)) if PARENT[th] else Matrix.Identity(3)
        piv = pos(hp)
        Dhip = acc.get(hp, Matrix.Identity(3))
        H = piv + Dhip @ (HIP0[side] - piv) + self.hips
        K0 = pos(sh)
        L1, L2 = (K0 - HIP0[side]).length, (ANKLE0[side] - K0).length
        v = target - H
        d = max(abs(L1 - L2) + 1e-3, min(v.length, (L1 + L2) * 0.999))
        u = v.normalized()
        ca = max(-1.0, min(1.0, (L1 * L1 + d * d - L2 * L2) / (2 * L1 * d)))
        w = pole - u * pole.dot(u)
        w = w.normalized() if w.length > 1e-6 else FWD
        thigh_dir = u * ca + w * math.sqrt(1 - ca * ca)
        K = H + thigh_dir * L1
        shin_dir = (H + u * d - K).normalized()
        self.rot[th] = rot_to(rest_dir(th), Dh.inverted() @ thigh_dir)
        Dt = Dh @ self.rot[th]
        self.rot[sh] = rot_to(rest_dir(sh), Dt.inverted() @ shin_dir)
        Ds = Dt @ self.rot[sh]
        if ft in BONES and D_foot is not None:
            self.rot[ft] = Ds.inverted() @ D_foot
            if to in BONES and D_toe is not None:
                self.rot[to] = D_foot.inverted() @ D_toe

    def foot_air(self, side, ankle, tilt=0.0):
        """Foot off the ground at an ankle position, toes tilted down (+)."""
        self.leg_ik(side, ankle, tilt, tilt)

    def _leg_ik(self, side, target, tilt=0.0, toe_tilt=0.0):
        th, sh, ft, to, hp = ("thigh", side), ("shin", side), ("foot", side), ("toe", side), ("hips", None)
        if th not in BONES or sh not in BONES:
            return
        Dh = self.R(hp)
        piv = pos(hp)
        H = piv + Dh @ (HIP0[side] - piv) + self.hips
        K0 = pos(sh)
        L1, L2 = (K0 - HIP0[side]).length, (ANKLE0[side] - K0).length
        v = target - H
        d = max(abs(L1 - L2) + 1e-3, min(v.length, (L1 + L2) * 0.999))
        u = v.normalized()
        ca = max(-1.0, min(1.0, (L1 * L1 + d * d - L2 * L2) / (2 * L1 * d)))
        w = FWD - u * FWD.dot(u)
        w = w.normalized() if w.length > 1e-6 else FWD
        thigh_dir = u * ca + w * math.sqrt(1 - ca * ca)        # knee points forward
        K = H + thigh_dir * L1
        shin_dir = (H + u * d - K).normalized()
        self.rot[th] = rot_to(rest_dir(th), Dh.inverted() @ thigh_dir)
        Dt = Dh @ self.rot[th]
        self.rot[sh] = rot_to(rest_dir(sh), Dt.inverted() @ shin_dir)
        Ds = Dt @ self.rot[sh]
        if ft in BONES:
            f0 = rest_dir(ft)
            self.rot[ft] = rot_to(f0, Ds.inverted() @ (Matrix.Rotation(math.radians(tilt), 3, LEFT) @ f0))
            Df = Ds @ self.rot[ft]
            if to in BONES:
                t0 = rest_dir(to)
                self.rot[to] = rot_to(t0, Df.inverted() @ (Matrix.Rotation(math.radians(toe_tilt), 3, LEFT) @ t0))


def foot_target(side, offset=0.0, lift=0.0, heel_up=0.0, toe_up=0.0, side_off=0.0):
    """Ankle position and foot/toe tilt for a foot placed on (or above) the ground."""
    base = FWD * offset + UP * lift + LEFT * side_off
    a0, b0 = ANKLE0[side], BALL0[side]
    if heel_up > 0:      # pivot on the ball of the foot
        r = Matrix.Rotation(math.radians(heel_up), 3, LEFT)
        ankle = b0 + r @ (a0 - b0)
        tilt, toe_tilt = heel_up, 0.0
    elif toe_up > 0:     # pivot on the heel
        heel = Vector((a0.x, a0.y, GROUND)) - FWD * 0.03
        r = Matrix.Rotation(math.radians(-toe_up), 3, LEFT)
        ankle = heel + r @ (a0 - heel)
        tilt, toe_tilt = -toe_up, -toe_up
    else:
        ankle, tilt, toe_tilt = a0.copy(), 0.0, 0.0
    return ankle + base, tilt, toe_tilt


LEG0 = {s: (HIP0[s] - ANKLE0[s]).length for s in "LR"}  # straight-leg reach (rest hip to ankle)


def _hips_z(planted, reach):
    """Highest hip offset the planted feet allow with legs at `reach` of full extension, or None."""
    best = None
    for side, ankle in planted:
        dx = Vector((ankle.x - HIP0[side].x, ankle.y - HIP0[side].y, 0.0)).length
        r = reach * LEG0[side]
        z = ankle.z + math.sqrt(max(r * r - dx * dx, 0.0)) - HIP0[side].z
        best = z if best is None else min(best, z)
    return best


def arms(p, hang=78, swing=(0.0, 0.0), elbow=(15.0, 15.0), hand=(0.0, 0.0)):
    """Arms hang `hang` degrees below horizontal (whatever the rest pose), swing forward/back,
    elbows bend forward, hands flex forward."""
    for i, side in enumerate(("L", "R")):
        # The collarbone joins in when the arm goes high or reaches far forward, as a real shoulder
        # does; without it the deltoid pinches and the arm looks stuck on.
        raise_ = 0.35 * max(0.0, 30.0 - hang)
        reach = 0.25 * max(0.0, swing[i] - 40.0)
        p.lower(side, "shoulder", -raise_)
        p.swing("shoulder", side, reach)
        p.lower(side, "upper_arm", hang - arm_drop(side) + raise_)
        p.swing("upper_arm", side, swing[i] - reach)
        p.swing("forearm", side, elbow[i])
        p.swing("hand", side, hand[i])


# ---- the clips: name -> (frames, loop, fn(t in 0..1) -> Pose) ------------------------------------
TAU = 2 * math.pi


def idle(t):
    p, w = Pose(), TAU * t
    p.hips = UP * (-0.006 * leg - 0.004 * leg * (1 + math.sin(w))) + LEFT * (0.012 * leg * math.sin(w))
    p.tilt("hips", -1.2 * math.sin(w))
    p.tilt("spine", 1.6 * math.sin(w))          # spine stays upright over the shifting hips
    p.lean("chest", 1.2 * math.sin(w + 0.6))     # breathing
    p.lean("neck", -0.8 * math.sin(w + 0.6))
    p.turn("head", 2.0 * math.sin(w * 1 + 1.2))
    for s in "LR":
        p.foot(s)
    lag = w - 0.7
    arms(p, 80 + 1.5 * math.sin(lag), swing=(1.5 * math.sin(lag), 1.5 * math.sin(lag)), elbow=(12, 12), hand=(6, 6))
    return p


def _gait_plan(t, stride, lift, stance, heel_strike, toe_off):
    """Foot targets for a walk/run cycle (in place). Left foot lands at t=0, right at t=0.5."""
    plan, planted = [], []
    for side, ph in (("L", t % 1.0), ("R", (t + 0.5) % 1.0)):
        if ph < stance:
            u = ph / stance
            tgt = foot_target(side, stride / 2 - stride * u,
                              heel_up=toe_off * smooth((u - 0.7) / 0.3),
                              toe_up=heel_strike * (1 - smooth(u / 0.18)))
            planted.append((side, tgt[0]))
        else:
            u = (ph - stance) / (1 - stance)
            off = -stride / 2 + stride * smooth(u)
            ankle = ANKLE0[side] + FWD * off + UP * (lift * math.sin(math.pi * u))
            tilt = lerp(toe_off, -heel_strike, smooth(u))
            tgt = (ankle, tilt, tilt)
        plan.append((side, tgt))
    return plan, planted


_CURVES = {}


def _hips_curve(args, reach, flight_arc):
    """Hip height over one cycle: as high as the planted feet allow; across flight phases (no foot
    down) a smooth arc between take-off and landing heights, `flight_arc` x leg high."""
    key = (args, reach, flight_arc)
    if key not in _CURVES:
        n = 240
        z = [_hips_z(_gait_plan(i / n, *args)[1], reach) for i in range(n)]
        known = [i for i in range(n) if z[i] is not None]
        out = list(z)
        for k, i in enumerate(known):
            j = known[(k + 1) % len(known)]
            gap = (j - i) % n
            for g in range(1, gap):
                u = g / gap
                out[(i + g) % n] = lerp(z[i], z[j], u) + flight_arc * leg * math.sin(math.pi * u)
        _CURVES[key] = out
    curve = _CURVES[key]
    return curve


def _gait(p, t, stride, lift, stance, heel_strike, toe_off, reach, flight_arc=0.0, extra_drop=0.0):
    args = (stride, lift, stance, heel_strike, toe_off)
    curve = _hips_curve(args, reach, flight_arc)
    x = (t % 1.0) * len(curve)
    i = int(x)
    p.hips.z += lerp(curve[i % len(curve)], curve[(i + 1) % len(curve)], x - i) - extra_drop
    for side, tgt in _gait_plan(t, *args)[0]:
        p.leg_ik(side, *tgt)


def walk(t):
    p, w = Pose(), TAU * t
    p.hips = LEFT * (0.025 * leg * math.sin(w))
    p.turn("hips", -6 * math.cos(w))
    p.tilt("hips", -3 * math.sin(w))
    p.turn("chest", 9 * math.cos(w - 0.3))
    p.tilt("spine2", 3 * math.sin(w))
    p.lean("spine", 4)
    p.turn("head", -3 * math.cos(w - 0.3))
    _gait(p, t, stride=0.62 * leg, lift=0.10 * leg, stance=0.6, heel_strike=18, toe_off=32, reach=0.975)
    a = math.cos(w - 0.5)                         # arms trail the legs slightly
    e = math.cos(w - 1.0)
    arms(p, 82, swing=(-16 * a, 16 * a), elbow=(4 + 10 * max(0, -e), 4 + 10 * max(0, e)),
         hand=(-4, -4))
    return p


def run(t):
    p, w = Pose(), TAU * t
    p.hips = LEFT * (0.015 * leg * math.sin(w))
    p.turn("hips", -9 * math.cos(w))
    p.turn("chest", 14 * math.cos(w - 0.35))
    p.lean("spine", 11)
    p.lean("neck", -8)
    _gait(p, t, stride=1.0 * leg, lift=0.30 * leg, stance=0.38, heel_strike=8, toe_off=40, reach=0.92,
          flight_arc=0.05)
    a = math.cos(w - 0.4)
    arms(p, 72, swing=(-34 * a, 34 * a), elbow=(70 + 15 * max(0, -a), 70 + 15 * max(0, a)), hand=(10, 10))
    return p


JUMP = [  # t, hips height (x leg), tuck (x leg), lean, arm hang, arm swing, toe point
    (0.00, 0.00, 0.0, 0, 80, 0, 0),
    (0.24, -0.30, 0.0, 28, 70, -55, 0),   # anticipation: crouch, arms back
    (0.36, 0.08, 0.0, -4, 40, 140, 25),   # push off: extend, arms throw up
    (0.55, 0.55, 0.30, -2, 30, 160, 25),  # peak: knees tucked
    (0.72, 0.18, 0.10, 6, 60, 60, 15),    # falling, legs reach for the ground
    (0.82, -0.24, 0.0, 22, 70, 15, 0),    # land: absorb
    (1.00, 0.00, 0.0, 0, 80, 0, 0),
]


def jump(t):
    p = Pose()
    for a, b in zip(JUMP, JUMP[1:]):
        if a[0] <= t <= b[0]:
            u = smooth((t - a[0]) / (b[0] - a[0]))
            h, tuck, ln, hang, sw, pt = [lerp(x, y, u) for x, y in zip(a[1:], b[1:])]
            break
    p.hips = UP * (h * leg)
    p.lean("spine", ln)
    p.lean("neck", -ln * 0.4)
    for s in "LR":
        if h <= 0.0:
            p.foot(s)
        else:   # airborne: feet follow the hips, knees tucked
            p.foot_air(s, ANKLE0[s] + UP * (h * leg + tuck * leg), pt)
    arms(p, hang, swing=(sw, sw), elbow=(20, 20), hand=(5, 5))
    return p


def _perp(v, axis):
    v = v - axis * v.dot(axis)
    return v.normalized() if v.length > 1e-6 else None


def _twist(a, b, axis):
    """Signed angle (radians) about `axis` from a to b, both taken perpendicular to it."""
    a, b = _perp(a, axis), _perp(b, axis)
    if a is None or b is None:
        return 0.0
    return math.atan2(axis.dot(a.cross(b)), max(-1.0, min(1.0, a.dot(b))))


def raise_forearm(p, side, elev, fwd, tilt, lean, palm=None):
    """A raised arm set by where it points, whatever the rest pose: the upper arm `elev` degrees above
    horizontal out to the side and `fwd` degrees forward; the forearm `tilt` degrees out from vertical (away
    from the head) and `lean` forward. The upper arm turns about itself so the elbow bends straight up (a hinge,
    not a twist); the forearm then turns so the palm faces `palm` (a world direction), as a real wrist does."""
    sd = -LEFT if side == "R" else LEFT
    ua, fa, hd = ("upper_arm", side), ("forearm", side), ("hand", side)
    if ua not in BONES or fa not in BONES:
        return
    e, f, a, g = (math.radians(x) for x in (elev, fwd, tilt, lean))
    ua_dir = (sd * (math.cos(e) * math.cos(f)) + UP * math.sin(e) + FWD * (math.cos(e) * math.sin(f))).normalized()
    fa_dir = (UP * (math.cos(a) * math.cos(g)) + sd * math.sin(a) + FWD * (math.cos(a) * math.sin(g))).normalized()
    P = p.D(PARENT[ua]) if PARENT.get(ua) else Matrix.Identity(3)
    Pi = P.inverted()
    t_ua, t_fa = Pi @ ua_dir, Pi @ fa_dir
    r0 = rest_dir(ua)
    R1 = rot_to(r0, t_ua)
    front0 = _perp(FWD, r0) or FWD             # the elbow bends forward at rest, as every clip assumes
    psi = _twist(R1 @ front0, t_fa, t_ua)
    p.rot[ua] = Matrix.Rotation(psi, 3, t_ua) @ R1
    Du = P @ p.rot[ua]
    p.rot[fa] = rot_to(rest_dir(fa), Du.inverted() @ fa_dir)
    if palm is not None and hd in BONES:
        phi = _twist(p.D(fa) @ PALM0[side], palm, fa_dir)
        phi = max(-math.radians(100), min(math.radians(100), phi))
        p.rot[fa] = Matrix.Rotation(phi, 3, Du.inverted() @ fa_dir) @ p.rot[fa]


def _palm0(side):
    """Which way the palm faces at rest. From the thumb when the hand has one (palm down and arm out to the
    side, a thumb points forward), else the usual rest pose: palms down in a T-pose, towards the thighs in an
    A-pose."""
    hd = ("hand", side)
    if hd not in BONES:
        return -UP
    d = rest_dir(hd)
    if ("thumb1", side) in BONES:
        t = _perp(pos(("thumb1", side)) - pos(hd), d)
        if t is not None:
            n = d.cross(t) * (-1 if side == "R" else 1)
            if n.length > 1e-6:
                return n.normalized()
    sd = -LEFT if side == "R" else LEFT
    return _perp(-UP - sd * 0.3, d) or -UP


# Wave: right hand up, palm forward, the forearm rocking side to side. How high and how far out the arm goes is
# fitted to the character (fit_wave): big heads, wide shoulders and bulky armour need the arm further out, or
# the hand waves inside the head. These are the defaults, used when the fit can't run.
WAVE = {"elev": 15.0, "fwd": 15.0, "tilt": 8.0, "amp": 18.0}


def _wave_arm(p, t, prm, side="R"):
    w = TAU * t
    for r in ("shoulder", "upper_arm", "forearm", "hand"):
        p.rot.pop((r, side), None)
    p.lower(side, "shoulder", -(6 + 0.3 * max(prm["elev"], 0)))   # the collarbone lifts with the arm
    raise_forearm(p, side, prm["elev"], prm["fwd"], prm["tilt"] + prm["amp"] * math.sin(2 * w), 8, palm=FWD)
    sd = -LEFT if side == "R" else LEFT
    out = 1 if FWD.cross(UP).dot(sd) > 0 else -1    # rotating about FWD by + takes "up" this way
    p._apply(("hand", side), FWD, out * 14 * math.sin(2 * w - 0.9))   # the hand follows through
    return p


def wave(t):
    p = idle(t)
    _wave_arm(p, t, WAVE)
    p.tilt("chest", 3)      # the body leans a little away from the raised arm
    p.tilt("head", 3)       # and so does the head
    return p


def fit_wave(meshes, side="R"):
    """Open the wave until the forearm and hand clear the head and body on this character: try poses in order
    of how far they are from the plain wave (arm lower, further forward, forearm tilted further out, a smaller
    swing) and keep the first that never goes in, sampled over the whole swing; failing that, the one that goes
    in least. Returns the chosen parameters and how many sampled arm points went in, before and after."""
    import arm_room
    keys = [k for k in (("shoulder", side), ("upper_arm", side), ("forearm", side), ("hand", side)) if k in BONES]
    if ("upper_arm", side) not in BONES or ("forearm", side) not in BONES:
        return dict(WAVE), None
    chain = []
    for j, k in enumerate(keys):
        names = _subtree(BONES[k])
        if j + 1 < len(keys):
            names -= _subtree(BONES[keys[j + 1]])
        chain.append((k, names))
    head_bones = _subtree(BONES[("head", None)]) if ("head", None) in BONES else set()
    rig.data.pose_position = "REST"
    dg = bpy.context.evaluated_depsgraph_get()
    rest = {}
    for o in meshes:
        ev = o.evaluated_get(dg)
        me = ev.to_mesh()
        n = len(me.vertices)
        co, nr = np.empty(n * 3), np.empty(n * 3)
        me.vertices.foreach_get("co", co)
        me.vertices.foreach_get("normal", nr)
        ev.to_mesh_clear()
        M = np.array(o.matrix_world)
        co = co.reshape(-1, 3) @ M[:3, :3].T + M[:3, 3]
        nr = nr.reshape(-1, 3) @ np.linalg.inv(M[:3, :3])
        nr /= np.maximum(np.linalg.norm(nr, axis=1, keepdims=True), 1e-9)
        rest[o.name] = (co, nr)
    rig.data.pose_position = "POSE"
    height = max(float(np.ptp(c[:, 2])) for c, _ in rest.values())
    room = arm_room.Room(meshes, rest, chain, head_bones, height,
                         upper_axis=(pos(("upper_arm", side)), pos(("forearm", side))))
    J = {k: pos(k) for k in keys}

    def hits(prm):
        n = tot = 0
        for t in [i / 16 for i in range(16)]:
            p = _wave_arm(Pose(), t, prm, side)   # the trunk at rest: the head and body don't move with the arm
            D = {k: p.D(k) for k in keys}
            Jp = {keys[0]: J[keys[0]]}
            for a, b in zip(keys, keys[1:]):
                Jp[b] = Jp[a] + D[a] @ (J[b] - J[a])
            h, s = room.hits(D, J, Jp)
            n, tot = n + h, tot + s
        return n, tot

    base = hits(WAVE)
    cands = [dict(elev=e, fwd=f, tilt=a, amp=m)
             for e in (15, 25, 5, -5) for f in (15, 30, 45) for a in (8, 16, 24, 32, 40) for m in (18, 12)]
    cands.sort(key=lambda c: abs(c["elev"] - 15) / 10 + abs(c["fwd"] - 15) / 15 + (c["tilt"] - 8) / 8
               + (18 - c["amp"]) / 6)
    best, best_n = dict(WAVE), base[0]
    if base[0] > 0:
        for c in cands:
            n, _ = hits(c)
            if n < best_n:
                best, best_n = c, n
            if n == 0:
                break
    return best, {"before": base[0], "after": best_n, "sampled": base[1], **room.counts}


def _rom_pose(i):
    """Range-of-motion test poses (QA only, not a game clip): each one pushes some joints to an extreme."""
    p = Pose()
    for sd in "LR":
        p.foot(sd)
    if i == 0:
        arms(p, 80)
    elif i == 1:                                   # arms overhead, sideways
        arms(p, -65)
    elif i == 2:                                   # arms straight forward
        arms(p, 85, swing=(80, 80))
    elif i == 3:                                   # elbows bent hard, hands to shoulders
        arms(p, 75, swing=(20, 20), elbow=(125, 125))
    elif i == 4:                                   # spine twist + side bend
        p.turn("spine", 15); p.turn("spine2", 12); p.turn("chest", 12); p.tilt("chest", 15)
        arms(p, 70)
    elif i == 5:                                   # bend forward
        p.lean("spine", 15); p.lean("spine2", 15); p.lean("chest", 15)
        arms(p, 80, swing=(30, 30))
    elif i == 6:                                   # deep squat, feet planted
        p.hips.z = -0.38 * leg
        for sd in "LR":
            p.foot(sd)
        p.lean("spine", 25)
        arms(p, 80, swing=(70, 70))
    elif i == 7:                                   # left knee up to the chest
        p.foot_air("L", ANKLE0["L"] + UP * (0.55 * leg) + FWD * (0.25 * leg), 20)
        arms(p, 70)
    elif i == 8:                                   # left leg out to the side
        p.foot_air("L", ANKLE0["L"] + UP * (0.18 * leg) + LEFT * (0.45 * leg), 0)
        arms(p, 45)
    elif i == 9:                                   # head turn + nod
        p.turn("neck", 25); p.turn("head", 25); p.lean("head", 20)
        arms(p, 80)
    return p


ROM_POSES = 10


def rom(t):
    return _rom_pose(min(ROM_POSES - 1, int(t * ROM_POSES)))


CLIPS = {"rom": (ROM_POSES * 10, False, rom),
         "idle": (60, True, idle), "walk": (32, True, walk), "run": (20, True, run),
         "jump": (40, False, jump), "wave": (40, True, wave)}

# ---- library clips: retarget a humanoid animation pack ------------------------------------------
# name -> (segments [(source action, first frame, last frame or None)], loops), from assets/animations/clips.json
# (the one clip table, shared with animate.py and the page). Clips with no segments stay procedural.
def _library_clips(table):
    try:
        data = json.loads(Path(table).read_text())
    except (OSError, ValueError):
        return {}
    return {c["id"]: ([tuple(seg) for seg in c["segments"]], bool(c["loop"]))
            for c in data.get("clips", []) if c.get("segments")}


LIBRARY_CLIPS = _library_clips(Path(library).with_name("clips.json")) if library else {}


def _role_parent(key):
    """The nearest ancestor of a role bone that is itself a role bone (on this skeleton)."""
    names = {pb.bone.name: k for k, pb in BONES.items()}
    b = BONES[key].bone.parent
    while b is not None:
        if b.name in names:
            return names[b.name]
        b = b.parent
    return None


ORDER = sorted(BONES, key=lambda k: len(BONES[k].bone.parent_recursive))
PARENT = {k: _role_parent(k) for k in BONES}


class Library:
    def __init__(self, path):
        before = set(bpy.data.objects)
        before_actions = set(bpy.data.actions)
        bpy.ops.import_scene.gltf(filepath=path)
        new = [o for o in bpy.data.objects if o not in before]
        self.rig = next(o for o in new if o.type == "ARMATURE")
        for o in new:
            if o is not self.rig:
                bpy.data.objects.remove(o, do_unlink=True)
        # The library's own actions: the ones this import added (Blender may have suffixed their names).
        self.actions = {re.sub(r"\.\d{3}$", "", clean_name(a.name)): a
                        for a in bpy.data.actions if a not in before_actions}
        present_s = {short(b.name): b.name for b in self.rig.data.bones}
        kind_s = next((k for k, t in NAMES.items()
                       if all(bone_name(t[r], "L") in present_s for r in ("hips", "upper_arm", "thigh", "shin"))), None)
        if kind_s is None:
            raise SystemExit("CLIPS_FAILED unknown skeleton in the animation library")
        self.bones = {}
        for r in ROLES:
            for side in (("L", "R") if r in SIDED else (None,)):
                n = present_s.get(bone_name(NAMES[kind_s][r], side or "L")) if r in NAMES[kind_s] else None
                if n:
                    self.bones[(r, side)] = self.rig.pose.bones[n]
        self.W = self.rig.matrix_world.copy()
        W3 = self.W.to_3x3()
        self.rest_rot = {k: (W3 @ pb.bone.matrix_local.to_3x3()).normalized() for k, pb in self.bones.items()}
        self.rest_pos = {k: self.W @ pb.bone.head_local for k, pb in self.bones.items()}
        # Facing: turn the library 180 degrees about the vertical if its toes point the other way.
        f = self.bones.get(("foot", "L")); t = self.bones.get(("toe", "L"))
        s_fwd = (self.rest_pos[("toe", "L")] - self.rest_pos[("foot", "L")]) if f and t else FWD
        self.Y = Matrix.Rotation(math.pi, 3, UP) if s_fwd.dot(FWD) < 0 else Matrix.Identity(3)
        self.leg = sum(self.rest_pos[("thigh", s)].z - self.rest_pos[("foot", s)].z for s in "LR") / 2
        self.scale = leg / max(self.leg, 1e-4)
        # Rest-pose correction per bone. Limbs copy the library's world DIRECTION (so a T-pose library
        # drives an A-pose character correctly): C turns the character's rest direction onto the library's.
        # The trunk, collarbones, neck and head copy only the library's CHANGE from its rest pose (C = I):
        # every rig draws those at its own angle, and forcing the library's angle moves the shoulders.
        # Bend each finger joint already has at rest beyond the library's (mostly straight) rest fingers.
        def bend(d_parent, d):
            return math.acos(max(-1.0, min(1.0, d_parent.dot(d))))
        self.curl0 = {}
        for k in BONES:
            par = PARENT.get(k) if "PARENT" in globals() else None
            if k[0] in FINGER_ROLES and k in self.bones and par in self.bones:
                self.curl0[k] = max(0.0, bend(rest_dir(par), rest_dir(k)) - bend(self._rest_dir(par), self._rest_dir(k)))
        # A finger already bent a lot at rest is either modelled closed (a fist: closing it further crushes it)
        # or has bones that zigzag (a misplaced chain). Either way it stays still; the hand's other fingers move.
        # The thumb's first joint doesn't count: how far a thumb splays from the hand at rest varies from model to
        # model (and with where its root was marked) without the thumb being closed.
        totals = {}
        for k, v in self.curl0.items():
            fk = (k[0].rstrip("123"), k[1])
            totals[fk] = totals.get(fk, 0.0) + (0.0 if k[0] == "thumb1" else v)
        self.still = {fk for fk, v in totals.items() if v > math.radians(60)}
        self.misplaced = {fk for fk, v in totals.items() if v > math.radians(150)}  # bones zigzag: removed below
        self.C = {}
        for k in BONES:
            if k in self.bones:
                limb = k[0] in ("upper_arm", "forearm", "hand", "thigh", "shin", "foot", "toe", *FINGER_ROLES)
                self.C[k] = rot_to(rest_dir(k), self.Y @ self._rest_dir(k)) if limb else Matrix.Identity(3)

    def _rest_dir(self, key):
        nxt = (NEXT.get(key[0]), key[1] if NEXT.get(key[0]) in SIDED else None)
        if nxt in self.bones:
            d = self.rest_pos[nxt] - self.rest_pos[key]
            if d.length > 1e-4:
                return d.normalized()
        b = self.bones[key].bone
        return (self.W.to_3x3() @ (b.tail_local - b.head_local)).normalized()

    def frames(self, segments):
        out = []
        for name, a, b in segments:
            act = self.actions[name]
            last = int(round(act.frame_range[1])) if b is None else b
            out += [(act, f) for f in range(a, last + 1)]
        return out

    def pose(self, act, frame):
        rig = self.rig
        if rig.animation_data is None:
            rig.animation_data_create()
        if rig.animation_data.action is not act:
            rig.animation_data.action = act
        scene.frame_set(frame)
        Y, W3 = self.Y, self.W.to_3x3()
        cur_rot = {k: (W3 @ pb.matrix.to_3x3()).normalized() for k, pb in self.bones.items()}
        cur_pos = {k: self.W @ pb.head for k, pb in self.bones.items()}
        D = {}
        for k in BONES:   # world-frame delta from the character's rest, per role bone
            if k in self.bones:
                d = cur_rot[k] @ self.rest_rot[k].inverted()
                D[k] = (Y @ d @ Y.transposed()) @ self.C[k]
        p = Pose()
        acc = {}
        for k in ORDER:
            if k not in D:
                acc[k] = acc.get(PARENT[k], Matrix.Identity(3)) if PARENT[k] else Matrix.Identity(3)
                continue
            par = acc.get(PARENT[k], Matrix.Identity(3)) if PARENT[k] else Matrix.Identity(3)
            if k[0] in FINGER_ROLES and PARENT[k] in self.bones:
                # Fingers copy how much each library joint turns (beyond its parent), not where it points:
                # pointing a finger that is already curled at rest (or much longer, like a claw) along the
                # library's straight-fingered direction twists it sideways or bends it through the palm.
                # The turn is carried into the character's hand frame, minus the bend the finger already has.
                def lib_delta(kk):
                    return Y @ (cur_rot[kk] @ self.rest_rot[kk].inverted()) @ Y.transposed()
                rel = lib_delta(PARENT[k]).inverted() @ lib_delta(k)
                Ch = self.C.get(("hand", k[1]), Matrix.Identity(3))
                q = (Ch.inverted() @ rel @ Ch).to_quaternion()
                # Bend only: drop the part of the turn that spins the finger about its own length (on a
                # thumb, whose rest pose differs most from the library's, that spin read as a loop).
                d = rest_dir(k)
                axis = q.axis - d * q.axis.dot(d)
                ang = q.angle * axis.length
                if axis.length > 1e-6:
                    q = Quaternion(axis.normalized(), ang)
                ang = max(0.0, ang - self.curl0.get(k, 0.0))
                if (k[0].rstrip("123"), k[1]) in self.still:
                    ang = 0.0
                local = Matrix.Rotation(ang, 3, q.axis) if ang > 1e-5 else Matrix.Identity(3)
                p.rot[k] = local
                acc[k] = par @ local
                continue
            p.rot[k] = par.inverted() @ D[k]
            acc[k] = D[k]
        hk = ("hips", None)
        p.hips = Y @ (cur_pos[hk] - self.rest_pos[hk]) * self.scale
        # Legs: IK so each foot lands where the library's foot lands (scaled), knee bending its way.
        for s in "LR":
            th, sh, ft = ("thigh", s), ("shin", s), ("foot", s)
            if not all(k in self.bones for k in (th, sh, ft)) or ft not in BONES:
                continue
            ankle = ANKLE0[s] + Y @ (cur_pos[ft] - self.rest_pos[ft]) * self.scale
            hip_s, knee_s = cur_pos[th], cur_pos[sh]
            u = Y @ (cur_pos[ft] - hip_s)
            k_ = Y @ (knee_s - hip_s)
            pole = k_ - u * (k_.dot(u) / max(u.length_squared, 1e-8))
            p.leg_ik_pole(s, ankle, pole if pole.length > 1e-4 else FWD, D.get(ft), D.get(("toe", s)), acc)
        return p


def library_clip(lib, name):
    segments, loop = LIBRARY_CLIPS[name]
    seq = lib.frames(segments)
    if loop and len(seq) > 1:
        seq = seq[:-1]          # the source's last frame repeats its first
    poses = [lib.pose(a, f) for a, f in seq]
    frames = len(poses) if loop else len(poses) - 1

    def fn(t):
        return poses[int(round(t * frames)) % len(poses)]
    return frames, loop, fn

source = {}
if library and Path(library).exists():
    lib = Library(library)
    FINGERS_STILL = sorted(f"{f}.{s}" for f, s in lib.still)
    FINGERS_MISPLACED = sorted(lib.misplaced)
    for pb in rig.pose.bones:     # keep the character still while the library is sampled
        pb.rotation_quaternion, pb.location = Quaternion(), Vector()
    for o in [o for o in scene.objects if o.type == "MESH"]:
        o.hide_viewport = True        # don't re-skin the character on every sampled frame
    for name in wanted:
        if name in LIBRARY_CLIPS and all(seg[0] in lib.actions for seg in LIBRARY_CLIPS[name][0]):
            if keep_own and all(norm(seg[0]) in OWN for seg in LIBRARY_CLIPS[name][0]):
                source[name] = "own"      # the model already has this animation, made for it
                continue
            CLIPS[name] = library_clip(lib, name)
            source[name] = "library"
    # A closed hand from the library (mid-idle: a relaxed fist) to test the finger rig on, below.
    if "idle" in LIBRARY_CLIPS and any(k[0] in FINGER_ROLES for k in BONES):
        seq = lib.frames(LIBRARY_CLIPS["idle"][0])
        if seq:
            FIST_POSE = lib.pose(*seq[len(seq) // 2])
    for o in [o for o in scene.objects if o.type == "MESH" and o.parent is not lib.rig]:
        o.hide_viewport = False
    lib.rig.animation_data.action = None
    bpy.data.objects.remove(lib.rig, do_unlink=True)
    for a in list(lib.actions.values()):
        bpy.data.actions.remove(a)

# ---- fingers: animate them only if the finger rig is sound -------------------------------------------
# Finger bones come from points marked on hand close-ups (rig_blender.py --finger-points: the rig's report
# says "placed"), or from a downloaded model's own rig. Test them: the finger bones must lie inside the mesh;
# fingers of any other origin must also not stretch the finger mesh when the hand closes. (Bending a low-poly
# knuckle 77 degrees stretches its edges anyway, so that test only screens bones that weren't placed on the
# mesh.) If the test fails, the finger bones are removed and their weights go to the hand: the hand moves in
# one piece, as on a rig without fingers.
from mathutils.bvhtree import BVHTree  # noqa: E402

_rig_report = {}
try:
    _rig_report = json.loads(Path(src).with_suffix(".json").read_text())
except (OSError, ValueError):
    pass
FINGERS_PLACED = isinstance(_rig_report.get("fingers"), dict) and "placed" in _rig_report["fingers"].values()


def _finger_gate():
    keys = [k for k in BONES if k[0] in FINGER_ROLES]
    if not keys:
        return "no finger bones"
    meshes = [o for o in scene.objects if o.type == "MESH"]
    dg = bpy.context.evaluated_depsgraph_get()
    trees = [BVHTree.FromObject(o, dg) for o in meshes]

    # Fingers placed on marked points have their joints on the mesh by construction; for them a bone may
    # also run within 1 cm of the surface (gaps between the pieces of jointed fingers). Other finger bones
    # must be inside: a misplaced finger often lies just under the skin of the palm.
    tol = 0.01 if FINGERS_PLACED else 0.0

    def inside(p):
        # Inside a closed surface the nearest point's normal faces away from p. Unlike counting crossings,
        # this holds where pieces overlap (jointed fingers: spheres through cylinders).
        best = None
        for t in trees:
            loc, nrm, _, d = t.find_nearest(p)
            if loc is not None and (best is None or d < best[2]):
                best = (loc, nrm, d)
        return best is not None and ((p - best[0]).dot(best[1]) < 0 or best[2] < tol)
    pts = [rig.matrix_world @ (pb.bone.head_local + (pb.bone.tail_local - pb.bone.head_local) * t)
           for k in keys for pb in (BONES[k],) for t in (0.25, 0.5, 0.75)]
    share = sum(inside(p) for p in pts) / len(pts)
    how = "marked points" if FINGERS_PLACED else "the model's own finger bones"
    if share < 0.9:
        return f"off: finger bones only {share:.0%} inside the fingers ({how})"
    if FINGERS_PLACED:
        return f"on ({how}, {share:.0%} inside)"
    if "FIST_POSE" not in globals():
        return f"on ({how}, no fist pose to test)"
    names = {BONES[k].bone.name for k in keys}
    worst = (0.0, 0.0)
    for o in meshes:
        idx = {g.index for g in o.vertex_groups if g.name in names}
        w = [sum(g.weight for g in v.groups if g.group in idx) for v in o.data.vertices]
        edges = [(a, b) for a, b in (e.vertices for e in o.data.edges) if w[a] > 0.5 and w[b] > 0.5]
        if not edges:
            continue

        def lengths():
            ev = o.evaluated_get(bpy.context.evaluated_depsgraph_get())
            me = ev.to_mesh()
            out = [(me.vertices[a].co - me.vertices[b].co).length for a, b in edges]
            ev.to_mesh_clear()
            return out
        l0 = lengths()
        for key, pb in BONES.items():
            r = REST[key]
            pb.rotation_quaternion = (r.inverted() @ FIST_POSE.R(key) @ r).to_quaternion()
        bpy.context.view_layer.update()
        l1 = lengths()
        for pb in BONES.values():
            pb.rotation_quaternion = Quaternion()
        bpy.context.view_layer.update()
        r = sorted(abs(b / a - 1) for a, b in zip(l0, l1) if a > 1e-7)
        if r:
            worst = max(worst, (r[len(r) // 2], r[int(len(r) * 0.95)]))
    if worst[0] > 0.08 or worst[1] > 0.6:
        return f"off: a closed hand stretches the fingers too much ({worst[0]:.2f} / {worst[1]:.2f}, {how})"
    return f"on ({how})"


def _remove_fingers(keys, only_listed=False):
    """Drop finger bones from the skeleton: their weights go to the hand, so the hand moves in one piece."""
    _names = {k: pb.name for k, pb in BONES.items()}
    for side in "LR":
        hand = BONES.get(("hand", side))
        if not hand:
            continue
        names = {BONES[k].bone.name for k in keys if k[1] == side}
        # Everything under the finger bones too (metacarpals sit between the hand and the fingers).
        names |= {c.name for n in names for c in rig.data.bones[n].children_recursive}
        if not only_listed:
            names |= {b.name for b in hand.bone.children if any(f in b.name.lower() for f in FINGERS)}
        for o in [o for o in scene.objects if o.type == "MESH"]:
            groups = [o.vertex_groups[n] for n in names if n in o.vertex_groups]
            if not groups:
                continue
            target = o.vertex_groups.get(hand.bone.name) or o.vertex_groups.new(name=hand.bone.name)
            idx = {g.index for g in groups}
            # Only vertices near the hand take the fingers' weight; elsewhere (a bad finger bone may have
            # reached into a leg) it's dropped and the vertex's other weights are rescaled.
            hh = rig.matrix_world @ hand.bone.head_local
            reach = 3.0 * (rig.matrix_world @ hand.bone.tail_local - hh).length + 0.05
            mw = o.matrix_world
            for v in o.data.vertices:
                w = sum(g.weight for g in v.groups if g.group in idx)
                if w <= 0:
                    continue
                if (mw @ v.co - hh).length <= reach:
                    target.add([v.index], w, "ADD")
                    continue
                rest = [(g.group, g.weight) for g in v.groups if g.group not in idx and g.weight > 0]
                total = sum(x for _, x in rest)
                for gi, x in rest:
                    o.vertex_groups[gi].add([v.index], x / total if total > 1e-6 else x, "REPLACE")
                if total <= 1e-6:
                    target.add([v.index], w, "ADD")
            for g in groups:
                o.vertex_groups.remove(g)
        bpy.context.view_layer.objects.active = rig
        bpy.ops.object.mode_set(mode="EDIT")
        for n in names:
            eb = rig.data.edit_bones.get(n)
            if eb:
                rig.data.edit_bones.remove(eb)
        bpy.ops.object.mode_set(mode="OBJECT")
    for k in keys:
        BONES.pop(k, None)
    # Edit mode rebuilds the pose bones: fetch the ones we hold again by name.
    for k, name in list(_names.items()):
        if k in BONES:
            BONES[k] = rig.pose.bones[name]


for pb in BONES.values():
    pb.rotation_mode = "QUATERNION"
FINGERS_STATUS = ("off: turned off in the viewer" if "--no-fingers" in argv else
                  "on (forced, no check)" if "--fingers-force" in argv else _finger_gate())
if not FINGERS_STATUS.startswith("on"):
    finger_keys = [k for k in BONES if k[0] in FINGER_ROLES]
    if finger_keys and not keep_own:
        _remove_fingers(finger_keys)   # a model's own rig keeps its bones; it just isn't animated there
    for k in finger_keys:
        BONES.pop(k, None)
elif not keep_own and globals().get("FINGERS_MISPLACED"):
    # Misplaced finger chains: their bones would drag the mesh of the fingers that do move; drop them.
    bad = [k for k in BONES if k[0] in FINGER_ROLES and (k[0].rstrip("123"), k[1]) in set(FINGERS_MISPLACED)]
    if bad:
        _remove_fingers(bad, only_listed=True)


def _isolate_fingers():
    """Each finger's skin follows only that finger. The heat map lets weight bleed between fingers that touch (the
    pinky's tip resting against the ring finger), and when one bends the other's skin is dragged into a spike.
    A vertex out on a finger (its finger's weight is on the middle or end bone) drops every other finger's weight;
    one at the base of the fingers (on the first bone, where they meet the palm and each other) drops only the
    other fingers' middle and end bones, so the web between fingers still blends. Returns the vertices changed."""
    changed = 0
    for side in "LR":
        role = {BONES[k].bone.name: (k[0][:-1], int(k[0][-1])) for k in BONES if k[0] in FINGER_ROLES and k[1] == side}
        if not role:
            continue
        for o in [o for o in scene.objects if o.type == "MESH"]:
            gi = {g.index: role[g.name] for g in o.vertex_groups if g.name in role}
            if not gi:
                continue
            for v in o.data.vertices:
                fw = [(g, gi[g.group], g.weight) for g in v.groups if g.group in gi and g.weight > 0]
                if len({f for _, (f, _), _ in fw}) < 2:
                    continue
                tot = {}
                for _, (f, _), w in fw:
                    tot[f] = tot.get(f, 0.0) + w
                dom = max(tot, key=tot.get)
                out_on_finger = max((w, n) for _, (f, n), w in fw if f == dom)[1] >= 2
                drop = [g.group for g, (f, n), _ in fw if f != dom and (out_on_finger or n >= 2)]
                if not drop:
                    continue
                keep = [(g.group, g.weight) for g in v.groups if g.group not in drop and g.weight > 0]
                total = sum(w for _, w in keep)
                if total <= 1e-6:
                    continue
                for g in drop:
                    o.vertex_groups[g].remove([v.index])
                for g, w in keep:
                    o.vertex_groups[g].add([v.index], w / total, "REPLACE")
                changed += 1
    return changed


if FINGERS_STATUS.startswith("on") and not keep_own:
    weight_stats["finger_isolation"] = _isolate_fingers()
print("FINGERS", FINGERS_STATUS)

# ---- bake each clip into its own action ------------------------------------------------------------
PALM0 = {sd: _palm0(sd) for sd in "LR"}
wave_fit = None
if "wave" in wanted:
    WAVE, wave_fit = fit_wave([o for o in scene.objects if o.type == "MESH"
                               and any(m.type == "ARMATURE" for m in o.modifiers)])
    print("WAVE", json.dumps({**WAVE, "fit": wave_fit}))
for pb in BONES.values():
    pb.rotation_mode = "QUATERNION"
hips_pb = BONES[("hips", None)]
# World offset -> the hips bone's own location space, including any scale on the rig (some exports put
# scale 100 on the armature and 0.01 on its parent).
HIPS_W2L = (rig.matrix_world @ hips_pb.bone.matrix_local).to_3x3().inverted()
made = []
clip_source = {}  # GLB clip name -> "library" | "procedural" | "own"
rig.animation_data_create()
for name in wanted:
    if name not in CLIPS or source.get(name) == "own":
        continue
    if keep_own and norm(name) in OWN:
        continue
    frames, loop, fn = CLIPS[name]
    act = bpy.data.actions.new(name.replace("_", " ").title().replace(" ", ""))
    clip_source[act.name] = source.get(name, "procedural")
    act.use_fake_user = True
    rig.animation_data.action = act
    for pb in rig.pose.bones:
        pb.rotation_quaternion, pb.location = Quaternion(), Vector()
    for f in range(0, frames + 1):
        p = fn(f / frames if not loop else (f % frames) / frames)
        for key, pb in BONES.items():
            r = REST[key]
            pb.rotation_quaternion = (r.inverted() @ p.R(key) @ r).to_quaternion()
            pb.keyframe_insert("rotation_quaternion", frame=f)
        hips_pb.location = HIPS_W2L @ p.hips
        hips_pb.keyframe_insert("location", frame=f)
    made.append(act.name)
    # Each action on its own NLA track, so the glTF exporter writes them all as separate animations.
    track = rig.animation_data.nla_tracks.new()
    track.name = act.name
    track.strips.new(act.name, 0, act)
    rig.animation_data.action = None

for a in own_actions:   # the model's own animations, under their own names
    track = rig.animation_data.nla_tracks.new()
    track.name = clean_name(a.name)
    track.strips.new(track.name, int(a.frame_range[0]), a)
    made.append(track.name)
    clip_source[track.name] = "own"

# Pieces that tear in these clips because some of their vertices follow a forearm, hand or finger and the rest the
# body (a hand hanging beside a hip plate, a strap hanging from a glove) are untangled (clean_weights.drop_minor_bones). Measured on the clips
# themselves: eight frames of each.
if made and not keep_own:
    def _coords(o):
        dg = bpy.context.evaluated_depsgraph_get()
        ev = o.evaluated_get(dg)
        me = ev.to_mesh()
        co = np.empty(len(me.vertices) * 3)
        me.vertices.foreach_get("co", co)
        ev.to_mesh_clear()
        return co.reshape(-1, 3)
    meshes = [o for o in scene.objects if o.type == "MESH" and any(m.type == "ARMATURE" for m in o.modifiers)]
    tracks = list(rig.animation_data.nla_tracks)
    for t in tracks:
        t.mute = True
    rig.data.pose_position = "REST"
    rest = {o.name: _coords(o) for o in meshes}
    rig.data.pose_position = "POSE"
    height = max((float(np.ptp(rest[o.name][:, 2])) for o in meshes), default=0.0)
    posed = {o.name: [] for o in meshes}
    for t in tracks:
        act = t.strips[0].action if t.strips else None
        if act is None:
            continue
        rig.animation_data.action = act
        f0, f1 = act.frame_range
        for u in (0.05, 0.18, 0.3, 0.42, 0.55, 0.68, 0.8, 0.93):
            scene.frame_set(int(round(f0 + (f1 - f0) * u)))
            for o in meshes:
                c = _coords(o)
                if len(c) == len(rest[o.name]):
                    posed[o.name].append(c)
    rig.animation_data.action = None
    for pb in rig.pose.bones:
        pb.rotation_quaternion, pb.location = Quaternion(), Vector()
    for t in tracks:
        t.mute = False
    scene.frame_set(0)
    distal, arm_chains = set(), set()
    for s_ in "LR":
        for k in (("shoulder", s_), ("upper_arm", s_)):
            if k in BONES:
                arm_chains |= {BONES[k].bone.name} | {c.name for c in BONES[k].bone.children_recursive}
        if ("forearm", s_) in BONES:
            distal |= {BONES[("forearm", s_)].bone.name} | {c.name for c in BONES[("forearm", s_)].bone.children_recursive}
    n = 0
    for o in meshes:
        pieces = clean_weights.torn_pieces(o.data, rest[o.name], posed[o.name], height)
        n += clean_weights.drop_minor_bones(o, pieces, distal, arm_chains)
    weight_stats["torn_pieces_fixed"] = n
    # Last: pieces that touch at rest share weights where they touch, so their seams can't open at a bent joint.
    weight_stats["seams_sealed"] = sum(clean_weights.seal_seams(o, rest[o.name], 0.002 * height) for o in meshes)

scene.render.fps = FPS
bpy.ops.export_scene.gltf(filepath=out_glb, export_format="GLB", export_animations=True,
                          export_animation_mode="NLA_TRACKS", export_skins=True, export_yup=True,
                          export_force_sampling=True)
report = {"skeleton": kind, "clips": made, "fps": FPS, "leg_m": round(leg, 3),
          "source": {n: clip_source.get(n, "procedural") for n in made},
          "arm_drop_deg": {s: round(arm_drop(s), 1) for s in "LR"}, "weights_fixed": weight_stats,
          "fingers": FINGERS_STATUS, "fingers_still": globals().get("FINGERS_STILL", []),
          "fingers_misplaced": [f"{f}.{s}" for f, s in globals().get("FINGERS_MISPLACED", [])],
          "bones_used": len(BONES), **({"wave": {**WAVE, "inside_body": wave_fit}} if wave_fit else {})}
Path(out_glb).with_suffix(".json").write_text(json.dumps(report, indent=1))
print("CLIPS", json.dumps(report))
