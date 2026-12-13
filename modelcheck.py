"""Checks on a prepared model's renders before rigging: which way is up, which side is the front, and
whether it's a single humanoid (one Claude call on four views; a toe cue from prepare.py breaks ties)."""

from __future__ import annotations

import io
from pathlib import Path

import pipeline


class RigError(RuntimeError):
    """A model can't be rigged automatically; the message says why, in plain words."""


ORIENT_SCHEMA = {
    "type": "object",
    "properties": {
        "head": {"type": "string", "enum": ["top", "left", "right", "bottom", "unclear"]},
        "front_view": {"type": "string", "enum": ["A", "B", "C", "D", "unclear"]},
        "front_evidence": {"type": "string", "enum": ["face", "body", "none"]},
        "humanoid": {"type": "boolean"},
        "problem": {"type": "string"},
    },
    "required": ["head", "front_view", "front_evidence", "humanoid", "problem"],
    "additionalProperties": False,
}

# Roll (degrees, in the front view's plane) that brings the head to the top of the image.
ROLL_FOR_HEAD = {"left": 90, "right": -90, "bottom": 180}
# The four renders: A = current front (camera at -Y), B = right (+X), C = back (+Y), D = left (-X).
# Turn (degrees about the vertical) that brings the side seen in each view round to face the camera.
YAW_FOR_VIEW = {"A": 0, "B": -90, "C": 180, "D": 90}
VIEW_NAMES = {"A": "front", "B": "right", "C": "back", "D": "left"}


def _grid(front_png: Path, views: dict) -> bytes:
    """Front (A), right (B), back (C), left (D) side by side in a 2x2 grid, each labelled."""
    from PIL import Image, ImageDraw
    tiles = [Image.open(front_png).convert("RGB")] + [Image.open(views[k]).convert("RGB")
                                                       for k in ("right", "back", "left")]
    s = 384
    out = Image.new("RGB", (2 * s, 2 * s), "white")
    d = ImageDraw.Draw(out)
    for i, (tile, label) in enumerate(zip(tiles, "ABCD")):
        x, y = (i % 2) * s, (i // 2) * s
        out.paste(tile.resize((s, s)), (x, y))
        d.rectangle((x + 6, y + 6, x + 40, y + 40), fill="white", outline="black")
        d.text((x + 17, y + 13), label, fill="black")
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def check_orientation(prep: dict) -> dict:
    """Claude looks at the model from four sides: where the head is (in view A), which view shows its front,
    and whether it's a single humanoid. Adds "front_by": "claude" | "toes" | "unclear"."""
    views = prep.get("views") or {}
    if all(k in views and Path(views[k]).exists() for k in ("right", "back", "left")):
        image = _grid(prep["preview_png"], views)
        layout = ("Four orthographic renders of one 3D character model, labelled A-D: the camera moves a "
                  "quarter turn round the model from one view to the next (C is the opposite side from A).")
    else:
        image = Path(prep["preview_png"]).read_bytes()
        layout = "One orthographic render of a 3D character model; treat it as view A."
    res = pipeline.claude_json([pipeline._image_block(image), {"type": "text", "text": f"""{layout}
It is about to be rigged with a humanoid skeleton.
head: where the character's head is in view A: top (standing upright), left or right (lying on its side, head at image-left / image-right), bottom (upside down), unclear.
front_view: which view shows the character's FRONT, i.e. its face, eyes, chest, the front of its feet and toes. Look for faces, eyes, glasses, mouths, belly buttons and toes. A back shows the back of the head, hair, buttocks, heels. Answer unclear only if no view shows a front at all.
front_evidence: face if you saw a face (eyes, mouth, glasses, nose) in that view; body if you judged only from body shape (chest, knees, feet, buttocks); none if it's a guess (e.g. a featureless mannequin).
humanoid: true if it's a single humanoid figure (head, two arms, two legs), however stylised (big heads, skeletons, chibis, food or object characters with arms and legs count).
problem: short note on anything that would stop automatic humanoid rigging (several characters, not humanoid, a weapon fused to the hand), else empty. Don't mention the orientation here."""}],
        ORIENT_SCHEMA, effort="medium")
    # Toe cue from prepare.py: feet stick out further in front of the legs than behind. Strong on most
    # characters, misleading on some chibis, so a visible face always wins over it.
    cue = prep.get("toe_cue") or {}
    f, b = cue.get("front_reach", 0.0), cue.get("back_reach", 0.0)
    strong = max(f, b) > 0.12 and max(f, b) > 2.5 * max(min(f, b), 0.01)
    weak = max(f, b) > 0.05 and max(f, b) > 1.8 * max(min(f, b), 0.01)
    toes = "A" if f > b else "C"
    res["front_by"] = "claude"
    if res["front_view"] == "unclear" or (res["front_evidence"] != "face" and strong
                                          and res["front_view"] in ("A", "C") and res["front_view"] != toes):
        if strong or (res["front_view"] == "unclear" and weak):
            res["front_view"], res["front_by"] = toes, "toes"
        else:
            res["front_by"] = "unclear"
    return res
