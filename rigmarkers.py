"""Joint markers for the Blender rig: Claude places 15 joint centres on the front render, then a
geometric pass on the render makes them rig-ready (symmetric, centred across each limb, shoulders inside
the silhouette).

Keys (preview pixels): chin, neck, groin on the centre line; l/r shoulder, elbow, arm (= wrist), hip,
knee, ankle. 'l' is the CHARACTER's left, which is on the image's right.
"""

from __future__ import annotations

import io
import math

import pipeline
from modelcheck import RigError

POINTS = {  # our key -> (schema name, what Claude is told)
    "chin": ("chin", "bottom of the chin, where it meets the neck"),
    "neck": ("neck_base", "base of the neck, where the neck meets the shoulders and chest"),
    "lshoulder": ("left_shoulder", "centre of the left shoulder JOINT: inside the top of the arm where it "
                                   "meets the torso, under the outer end of the collarbone, not on the outer edge of the shoulder"),
    "rshoulder": ("right_shoulder", "centre of the right shoulder joint (same rule)"),
    "lelbow": ("left_elbow", "centre of the left elbow joint, where the arm bends"),
    "relbow": ("right_elbow", "centre of the right elbow joint"),
    "larm": ("left_wrist", "centre of the left wrist: where the hand starts (base of the palm). Ignore gloves, "
                           "bracers and sleeves: the joint is at the hand, not at the end of the clothing"),
    "rarm": ("right_wrist", "centre of the right wrist (same rule)"),
    "lhip": ("left_hip", "centre of the left hip joint: where the thigh bone meets the pelvis, a little above "
                         "and outside the crotch, in the middle of the leg's width"),
    "rhip": ("right_hip", "centre of the right hip joint"),
    "lknee": ("left_knee", "centre of the left knee joint"),
    "rknee": ("right_knee", "centre of the right knee joint"),
    "lankle": ("left_ankle", "centre of the left ankle joint, just above the foot (inside any boot)"),
    "rankle": ("right_ankle", "centre of the right ankle joint"),
    "groin": ("groin", "the crotch, where the legs meet"),
}
PAIRS = [("lshoulder", "rshoulder"), ("lelbow", "relbow"), ("larm", "rarm"), ("lhip", "rhip"),
         ("lknee", "rknee"), ("lankle", "rankle")]
CHAINS = [("lshoulder", "lelbow", "larm"), ("rshoulder", "relbow", "rarm"),
          ("lhip", "lknee", "lankle"), ("rhip", "rknee", "rankle")]

SCHEMA = {
    "type": "object",
    "properties": {
        **{name: {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}},
                  "required": ["x", "y"], "additionalProperties": False} for name, _ in POINTS.values()},
        "usable": {"type": "boolean"},
        "problem": {"type": "string"},
        "held": {"type": "object", "properties": {
            "hand": {"type": "string", "enum": ["left", "right", "both", "none"]},
            **{k: {"type": "number"} for k in ("x0", "y0", "x1", "y1")}},
            "required": ["hand", "x0", "y0", "x1", "y1"], "additionalProperties": False},
    },
    "required": [n for n, _ in POINTS.values()] + ["usable", "problem", "held"],
    "additionalProperties": False,
}


def locate(png: bytes, size: int) -> tuple[dict, dict | None]:
    """Claude's joint centres in preview pixels (our keys), and the object held in a hand, if any:
    {"hand": "left" | "right" | "both", "box": [x0, y0, x1, y1]} in preview pixels."""
    lines = "\n".join(f"- {name}: {desc}" for name, desc in POINTS.values())
    data = pipeline.claude_json([pipeline._image_block(png), {"type": "text", "text": f"""Front orthographic render ({size}x{size} px) of a 3D character facing the camera, to be rigged with a skeleton.
Give pixel coordinates (x right, y down, origin top-left) of these JOINT CENTRES, i.e. where the bones pivot, inside the body:
{lines}
'left' means the CHARACTER's left, which is on the RIGHT side of the image.
Be precise: a joint placed on the surface or a few centimetres off makes the animation drag the wrong parts of the mesh.
usable: false if this isn't a single humanoid facing front in a T- or A-pose (explain in problem).
held: if the character holds a separate object in a hand (weapon, staff, tool, torch, shield), which hand holds it (the CHARACTER's left or right; both for a two-handed grip) and a box x0, y0, x1, y1 in pixels tightly around the object only, not the hand or arm. hand none and a zero box otherwise. Clothing, bags and things worn on the body are not held."""}], SCHEMA, effort="high")
    if not data["usable"]:
        raise RigError(f"Claude couldn't place the joints: {data['problem']}")
    markers = {key: {"x": float(data[name]["x"]), "y": float(data[name]["y"])} for key, (name, _) in POINTS.items()}
    h = data.get("held") or {}
    box = [float(h.get(k, 0)) for k in ("x0", "y0", "x1", "y1")]
    held = None
    if h.get("hand") in ("left", "right", "both") and box[2] - box[0] > 2 and box[3] - box[1] > 2:
        held = {"hand": h["hand"], "box": box}
    return markers, held


def _silhouette(png: bytes, threshold: int = 14):
    from PIL import Image
    im = Image.open(io.BytesIO(png)).convert("RGB")
    w, h = im.size
    px = im.load()
    corners = [px[3, 3], px[w - 4, 3], px[3, h - 4], px[w - 4, h - 4]]
    bg = tuple(sum(c[i] for c in corners) // len(corners) for i in range(3))

    def on(x, y):
        x, y = int(round(x)), int(round(y))
        if not (0 <= x < w and 0 <= y < h):
            return False
        c = px[x, y]
        return max(abs(c[i] - bg[i]) for i in range(3)) > threshold
    return on, w, h


def _edge(on, x, y, dx, dy, limit):
    """Distance along (dx, dy) from (x, y) to the last mesh pixel, or None if it never leaves the mesh."""
    for s in range(1, int(limit)):
        if not on(x + dx * s, y + dy * s):
            return s - 1
    return None


def refine(png: bytes, m: dict) -> dict:
    """Symmetric, centre line, each limb joint centred across its limb, shoulders inside the silhouette."""
    on, w, h = _silhouette(png)
    cx = w / 2.0
    out = {k: dict(v) for k, v in m.items()}
    for k in ("chin", "neck", "groin"):
        out[k]["x"] = cx
    for l, r in PAIRS:  # left is image-right
        d = (abs(out[l]["x"] - cx) + abs(out[r]["x"] - cx)) / 2
        y = (out[l]["y"] + out[r]["y"]) / 2
        out[l], out[r] = {"x": cx + d, "y": y}, {"x": cx - d, "y": y}

    # Centre elbows, wrists, knees and ankles across the limb (perpendicular to the limb direction).
    limit = w * 0.12
    for a, b, c in CHAINS:
        for prev, joint, nxt in ((a, b, c), (b, c, None)):
            p, q = out[prev], out[joint]
            ex, ey = q["x"] - p["x"], q["y"] - p["y"]
            n = math.hypot(ex, ey) or 1.0
            nx, ny = -ey / n, ex / n
            if not on(q["x"], q["y"]):
                continue
            d1, d2 = _edge(on, q["x"], q["y"], nx, ny, limit), _edge(on, q["x"], q["y"], -nx, -ny, limit)
            if d1 is not None and d2 is not None:
                shift = (d1 - d2) / 2
                q["x"], q["y"] = q["x"] + nx * shift, q["y"] + ny * shift

    # Shoulders: the joint sits inside the deltoid, at least ~half the upper arm's thickness in from the
    # silhouette's outer edge at that height.
    for sh, el in (("lshoulder", "lelbow"), ("rshoulder", "relbow")):
        s, e = out[sh], out[el]
        mx, my = (s["x"] + e["x"]) / 2, (s["y"] + e["y"]) / 2
        ex, ey = e["x"] - s["x"], e["y"] - s["y"]
        n = math.hypot(ex, ey) or 1.0
        nx, ny = -ey / n, ex / n
        d1, d2 = _edge(on, mx, my, nx, ny, limit), _edge(on, mx, my, -nx, -ny, limit)
        thick = (d1 + d2) if d1 is not None and d2 is not None else w * 0.05
        outward = 1 if s["x"] > cx else -1
        x = s["x"]
        while on(x + outward, s["y"]) and abs(x - cx) < w / 2:
            x += outward
        max_off = abs(x - cx) - 0.5 * thick
        if abs(s["x"] - cx) > max_off > 0:
            s["x"] = cx + outward * max_off
    for l, r in PAIRS:  # re-symmetrise after the per-side fixes
        d = (abs(out[l]["x"] - cx) + abs(out[r]["x"] - cx)) / 2
        y = (out[l]["y"] + out[r]["y"]) / 2
        out[l], out[r] = {"x": cx + d, "y": y}, {"x": cx - d, "y": y}
    return out


def place(png: bytes, size: int) -> tuple[dict, dict | None]:
    """Refined joint markers and the held object (see locate)."""
    markers, held = locate(png, size)
    return refine(png, markers), held


def held_to_world(held: dict | None, preview: dict) -> dict | None:
    """The held object's box in world metres (x across, z up), and which hand bone side holds it (L/R; a
    two-handed grip goes to the right hand), for clips.py."""
    if not held:
        return None
    s, o, cz = preview["size_px"], preview["ortho_m"], preview["centre_z_m"]
    x0, y0, x1, y1 = held["box"]
    xs = sorted(((x0 / s - 0.5) * o, (x1 / s - 0.5) * o))
    zs = sorted((cz + (0.5 - y0 / s) * o, cz + (0.5 - y1 / s) * o))
    return {"side": "L" if held["hand"] == "left" else "R", "hand": held["hand"], "box_m": [xs[0], zs[0], xs[1], zs[1]]}


def markers_to_world(px: dict, prep: dict) -> dict:
    """Preview pixels -> world centimetres on the front plane (x across, y up from the feet), as
    blender/fit_joints.py reads them ("world_cm")."""
    pv = prep["preview"]
    s, o, cz = pv["size_px"], pv["ortho_m"], pv["centre_z_m"]
    return {k: {"x": round((v["x"] / s - 0.5) * o * 100, 3), "y": round((cz + (0.5 - v["y"] / s) * o) * 100, 3)}
            for k, v in px.items()}


NAMES = {"chin": "chin", "neck": "neck", "groin": "groin", "shoulder": "shoulder", "elbow": "elbow",
         "arm": "wrist", "hip": "hip", "knee": "knee", "ankle": "ankle"}


def _label(key: str) -> str:
    if key in NAMES:
        return NAMES[key]
    return ("left " if key[0] == "l" else "right ") + NAMES[key[1:]]


def check(m: dict, png: bytes | None = None) -> list[dict]:
    """Sanity check of joint markers (preview pixels) before rigging: [{"keys": [...], "message": ...}], empty
    when they look fine. The model is in a T- or A-pose, so limbs are nearly straight, the trunk and legs go
    down in order and each side stays on its side. Warnings only: the user can rig anyway."""
    issues: list[dict] = []

    def add(keys, msg):
        issues.append({"keys": list(keys), "message": msg})

    def pt(k):
        return m[k]["x"], m[k]["y"]
    if not (m["chin"]["y"] < m["neck"]["y"] < m["groin"]["y"]):
        add(("chin", "neck", "groin"), "Chin, neck and groin should go down the body in that order.")
    cx = (m["chin"]["x"] + m["neck"]["x"] + m["groin"]["x"]) / 3
    for s, side in (("l", 1), ("r", -1)):
        wrong = [s + j for j in ("shoulder", "elbow", "arm", "hip", "knee", "ankle") if (m[s + j]["x"] - cx) * side < 0]
        if wrong:
            add(wrong, f"{', '.join(_label(k) for k in wrong).capitalize()}: on the wrong side "
                       "(the character's left is on the image's right).")
        if not (m[s + "hip"]["y"] < m[s + "knee"]["y"] < m[s + "ankle"]["y"]):
            add((s + "hip", s + "knee", s + "ankle"), f"The {_label(s + 'hip')}, knee and ankle should go down in that order.")
        for a, b, c in ((s + "shoulder", s + "elbow", s + "arm"), (s + "hip", s + "knee", s + "ankle")):
            (ax, ay), (bx, by), (qx, qy) = pt(a), pt(b), pt(c)
            l1, l2 = math.hypot(bx - ax, by - ay), math.hypot(qx - bx, qy - by)
            chain = math.hypot(qx - ax, qy - ay)
            bend = abs((qx - ax) * (ay - by) - (ax - bx) * (qy - ay)) / chain if chain > 1e-6 else 0.0
            if min(l1, l2) < 0.4 * max(l1, l2):
                add((b,), f"The {_label(b)} splits the limb very unevenly ({l1:.0f} px above, {l2:.0f} px below).")
            elif bend > 0.2 * (l1 + l2):
                add((b,), f"The limb bends sharply at the {_label(b)}; in a T- or A-pose it should be almost straight.")
    if png:
        # The background is one flat colour, so any difference means mesh: a tight threshold keeps
        # black boots and dark cloth (on the default black background) on the body.
        on, w, h = _silhouette(png, threshold=3)
        r = max(4, int(w * 0.01))
        off = [k for k, v in m.items() if not any(on(v["x"] + dx, v["y"] + dy)
                                                   for dx in (-r, 0, r) for dy in (-r, 0, r))]
        if off:
            add(off, f"{', '.join(_label(k) for k in off).capitalize()}: not on the body.")
    return issues


def default_markers(prep: dict) -> dict:
    """Rough starting positions (preview pixels) for the marker editor when Claude can't place the joints:
    an average 1.8 m humanoid in an A-pose, arms spread to the model's width. Never used to rig unedited."""
    pv = prep["preview"]
    size, o, cz = pv["size_px"], pv["ortho_m"], pv["centre_z_m"]
    hand = max(0.3, prep.get("width_m", 1.4) / 2 * 0.85)

    def px(x_m, z_m):
        return {"x": (x_m / o + 0.5) * size, "y": (0.5 - (z_m - cz) / o) * size}
    side = {"shoulder": (0.17, 1.42), "elbow": ((0.17 + hand) / 2, 1.30), "arm": (hand, 1.18),
            "hip": (0.10, 0.92), "knee": (0.11, 0.50), "ankle": (0.11, 0.08)}
    out = {"chin": px(0, 1.56), "neck": px(0, 1.48), "groin": px(0, 0.86)}
    for name, (x, z) in side.items():
        out["l" + name], out["r" + name] = px(x, z), px(-x, z)
    return out


# ---------------------------------------------------------------- fingers (blender/hand_view.py close-up)

_PT = {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}},
       "required": ["x", "y"], "additionalProperties": False}
_CHAIN = {"type": "object", "properties": {"root": _PT, "joint1": _PT, "joint2": _PT, "tip": _PT},
          "required": ["root", "joint1", "joint2", "tip"], "additionalProperties": False}
FINGER_SCHEMA = {
    "type": "object",
    "properties": {
        "hand": {"type": "string", "enum": ["fingers", "mitten", "unclear"]},
        "fingers": {"type": "array", "items": _CHAIN},
        "thumb_view": {"type": "string", "enum": ["A", "B", "none"]},
        "thumb": _CHAIN,
        "problem": {"type": "string"},
    },
    "required": ["hand", "fingers", "thumb_view", "thumb", "problem"],
    "additionalProperties": False,
}


def locate_fingers(back_png: bytes, front_png: bytes, view: dict, review: str = "") -> dict | None:
    """Claude marks the finger joints on two close-ups of the left hand (blender/hand_view.py): A from the back
    of the hand, B from the thumb's side. Returns {"fingers": [[root, joint1, joint2, tip] in image A,
    from the index side to the little finger], "thumb": ("A" | "B", [root, joint1, joint2, tip])} in pixels, or
    None when the hand has nothing to rig (a mitten, no thumb, fewer than 2 fingers besides the thumb)."""
    a, b = view["back"], view["front"]
    data = pipeline.claude_json([
        {"type": "text", "text": "Image A:"}, pipeline._image_block(back_png),
        {"type": "text", "text": "Image B:"}, pipeline._image_block(front_png),
        {"type": "text", "text": f"""Two close-ups ({a['size_px']} px square) of the same 3D character's LEFT hand, about to get a finger rig.
A: seen straight on from the back of the hand; the wrist is at about ({a['wrist_px'][0]:.0f}, {a['wrist_px'][1]:.0f}) and the fingers point roughly to the right. The thumb's side is at the bottom of A (the thumb can be hidden under the palm in this view).
B: the same hand seen from the thumb's side; the wrist is at about ({b['wrist_px'][0]:.0f}, {b['wrist_px'][1]:.0f}), the fingers still point right, the back of the hand is up and the palm down. The thumb is nearest the camera and usually shows best here.
hand: fingers if separate fingers can be seen; mitten if they are one block (a mitten, a cartoon block hand, a fused fist); unclear if you can't tell.
fingers: in image A, every finger EXCEPT the thumb, ordered from the index side (nearest the thumb) to the little finger.
thumb_view: the image where the thumb is clearest (A or B), or none if the hand has no thumb.
thumb: the thumb in that image (zeros if none).
For each finger and the thumb, pixel coordinates (x right, y down) of the CENTRE of the finger (inside it, not its edge) at:
- root: where it leaves the palm (thumb: where its base meets the palm, near the wrist; others: the knuckle where the finger joins the hand),
- joint1: the next joint along the finger,
- joint2: the joint after that (thumb: halfway between joint1 and the tip),
- tip: the end of the finger.
Follow the finger even if it's curled. Be precise: these become the finger bones.
problem: short note on anything unusual (hidden fingers, a held object), else empty.{review}"""}], FINGER_SCHEMA, effort="high")
    locate_fingers.last = data  # the raw answer, for debugging

    def chain(c):
        return [(c[k]["x"], c[k]["y"]) for k in ("root", "joint1", "joint2", "tip")]
    fingers = [chain(f) for f in data["fingers"]]
    if data["hand"] != "fingers" or data["thumb_view"] == "none" or not 2 <= len(fingers) <= 4:
        return None
    return {"fingers": fingers, "thumb": (data["thumb_view"], chain(data["thumb"])), "problem": data["problem"]}


# Finger names for each count of fingers besides the thumb: with 3 the index is dropped, with 2 also the
# middle finger (cartoon hands with 3 or 4 fingers keep their outer fingers).
FINGER_NAMES = {4: ["index", "middle", "ring", "pinky"], 3: ["middle", "ring", "pinky"], 2: ["ring", "pinky"]}


def fingers_to_world(found: dict, view: dict) -> dict:
    """locate_fingers' pixels -> points on each close-up's camera plane plus the view direction, for
    rig_blender.py --finger-points (which finds the depth by casting the ray through the finger)."""
    def pt(xy, m):
        s, sc = m["size_px"], m["scale_m"]
        c, r, u = m["centre"], m["right"], m["up"]
        a, b = (xy[0] / s - 0.5) * sc, (0.5 - xy[1] / s) * sc
        return {"p": [c[i] + r[i] * a + u[i] * b for i in range(3)], "v": m["view"], "s": sc}
    a = view["back"]
    thumb_view, thumb = found["thumb"]
    tm = view["back"] if thumb_view == "A" else view["front"]
    return {"names": FINGER_NAMES[len(found["fingers"])],
            "fingers": [[pt(p, a) for p in f] for f in found["fingers"]],
            "thumb": [pt(p, tm) for p in thumb]}


def _segs_cross(a, b, c, d) -> bool:
    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return (orient(a, b, c) * orient(a, b, d) < 0) and (orient(c, d, a) * orient(c, d, b) < 0)


def check_fingers(found: dict, size: int, wrist=None) -> list[tuple[str, str]]:
    """Sanity check of Claude's finger marks in image A (and the thumb in its image): [(finger, reason)].
    A finger is a chain root -> joint1 -> joint2 -> tip that bends one way; it doesn't fold back on itself,
    zigzag, or cross another finger."""
    names = ["index", "middle", "ring", "pinky"][-len(found["fingers"]):] if len(found["fingers"]) < 4 else \
        ["index", "middle", "ring", "pinky"]
    chains = {n: c for n, c in zip(names, found["fingers"])}
    chains["thumb"] = found["thumb"][1]
    issues = []
    for name, c in chains.items():
        segs = [(c[i + 1][0] - c[i][0], c[i + 1][1] - c[i][1]) for i in range(3)]
        if any(math.hypot(*sg) < 0.01 * size for sg in segs):
            issues.append((name, "two of its points sit on top of each other"))
            continue
        if wrist is not None and (name != "thumb" or found["thumb"][0] == "A"):
            out = (c[0][0] - wrist[0], c[0][1] - wrist[1])
            if math.hypot(*out) > 0.02 * size and (out[0] * segs[0][0] + out[1] * segs[0][1]) < 0:
                issues.append((name, "its first bone points back towards the wrist"))
                continue
        turns = []
        for u, v in zip(segs, segs[1:]):
            cross, dot = u[0] * v[1] - u[1] * v[0], u[0] * v[0] + u[1] * v[1]
            turns.append(math.degrees(math.atan2(cross, dot)))
        if any(abs(t) > 120 for t in turns):
            issues.append((name, "the chain folds back on itself"))
        elif len(turns) == 2 and turns[0] * turns[1] < 0 and min(abs(turns[0]), abs(turns[1])) > 35:
            issues.append((name, "the chain zigzags (bends one way, then the other)"))
    fingers = [(n, c) for n, c in chains.items() if n != "thumb"]
    for i, (n1, c1) in enumerate(fingers):
        for n2, c2 in fingers[i + 1:]:
            if any(_segs_cross(c1[a], c1[a + 1], c2[b], c2[b + 1]) for a in range(3) for b in range(3)):
                issues.append((n1, f"it crosses the {n2} finger"))
    return issues


def draw_fingers(png: bytes, chains: list, labels: list[str]) -> bytes:
    """The marks drawn on the close-up (for Claude to review its own answer)."""
    from PIL import Image, ImageDraw
    im = Image.open(io.BytesIO(png)).convert("RGB")
    d = ImageDraw.Draw(im)
    cols = ["#e03131", "#f08c00", "#2f9e44", "#1c7ed6", "#9c36b5"]
    for k, (c, lab) in enumerate(zip(chains, labels)):
        col = cols[k % len(cols)]
        d.line([tuple(p) for p in c], fill=col, width=4)
        for x, y in c:
            d.ellipse([x - 5, y - 5, x + 5, y + 5], fill=col, outline="black")
        d.text((c[-1][0] + 6, c[-1][1] - 6), lab, fill=col)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def locate_fingers_checked(back_png: bytes, front_png: bytes, view: dict, log=print) -> dict | None:
    """locate_fingers, then check_fingers; if some fingers look wrong, Claude reviews its own marks (drawn on
    the close-ups) with the problems listed and answers again. The answer with fewer problems is kept, and
    found["issues"] lists what's still wrong (those fingers can be fixed by hand in the viewer)."""
    found = locate_fingers(back_png, front_png, view)
    if not found:
        return None
    size = view["back"]["size_px"]
    wrist = view["back"]["wrist_px"]
    issues = check_fingers(found, size, wrist)
    if issues:
        names = ["index", "middle", "ring", "pinky"][-len(found["fingers"]):]
        log("  some finger marks look wrong (" + "; ".join(f"{n}: {r}" for n, r in issues) + "): asking Claude to check them")
        tv, tc = found["thumb"]
        a = draw_fingers(back_png, found["fingers"] + ([tc] if tv == "A" else []), names + (["thumb"] if tv == "A" else []))
        b = draw_fingers(front_png, [tc], ["thumb"]) if tv == "B" else front_png
        review = ("\n\nREVIEW: images A and B show your previous marks drawn on them (coloured chains, labelled). "
                  "These look wrong: " + "; ".join(f"{n} finger: {r}" for n, r in issues) +
                  ". Look again at the hand itself and give the full corrected answer (all fingers and the thumb). "
                  "Each chain must run along ONE finger from where it leaves the palm to its tip.")
        again = locate_fingers(a, b, view, review)
        if again:
            issues2 = check_fingers(again, size, wrist)
            if len(issues2) < len(issues):
                found, issues = again, issues2
    found["issues"] = issues
    return found
