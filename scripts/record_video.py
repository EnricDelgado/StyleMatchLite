"""Record the StyleMatch Lite demo video in demo mode: Playwright drives the page, Chrome's screencast captures
every frame at 1920x1080, then ffmpeg + Pillow cut it into scenes with short Spanish captions, speed up the
waits, add a title card, a card showing the exported CSV, and the closing "StyleMatch Lite" card.

    .venv/bin/python -m pip install -r requirements-dev.txt     # Playwright + Chromium (once)
    .venv/bin/python scripts/record_video.py                    # -> entregas/video/stylematch-lite-demo.mp4
    .venv/bin/python scripts/record_video.py --video out.mp4 --frames out_frames/

It starts its own demo server (./server.py --demo) on --port (8770) with STYLEMATCH_DATA_DIR in a fresh
temporary folder, so no earlier favourites, rigs or jobs show up, and stops it at the end. Needs Blender (the
Animate step really rigs the character) and ffmpeg (PATH, or Playwright's copy). No Claude calls.

The animated character is "Cute Skull Character" (Sketchfab, Free Standard: usable, not redistributable), so it
is not in the repository: make it once as a local extra demo character, outside the repository, and pass it
with --extra-characters (the folder is given to the server as STYLEMATCH_DEMO_EXTRA):

    ./run.sh                     # live mode, with SKETCHFAB_API_TOKEN; Animate the skull once from a search
    STYLEMATCH_DATA_DIR=<that run's data dir> .venv/bin/python scripts/record_demo.py character <work_id> \
        cute-skull --dest ~/stylematch-extra --no-fingers        # its hands are mittens: no finger bones
    .venv/bin/python scripts/record_video.py --extra-characters ~/stylematch-extra

--character picks another demo character to animate (e.g. polypizza:TFlEjNafR1, bundled; then the licence step
keeps CC0 only and the source filter shows Poly Pizza).

Storyboard: type a style and search -> results with score and reason -> licence filter (search again, CC BY
off), min-score and source filters -> favourites and CSV export -> Animate the character, its progress, the 3D
viewer switching clips -> the joint editor (Fix rig) -> end card.
"""

from __future__ import annotations

import argparse
import base64
import csv
import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SKULL = "sketchfab:05ce29be779f4f82bd9645ee20ed62b0"   # Cute Skull Character, Yoo Game Art (Free Standard)
# per character: the second favourite, the licences unticked before searching again, the source filter
PLANS = {
    SKULL: {"second": "sketchfab:b020b3f36ca640f788abc539cfef831f", "untick": ["by"], "source": "sketchfab",
            "caption": "Solo licencias aptas para un juego. Aquí: CC0 y Free Standard"},
    "polypizza:TFlEjNafR1": {"second": "polypizza:kKtL4zvS3n", "untick": ["by", "free-st"], "source": "polypizza",
                             "caption": "Solo licencias aptas para un juego. Aquí: solo CC0"},
}
STYLE = "chunky low-poly cartoon characters, flat colours, simple rounded shapes, big heads, toy-like proportions"
SUBJECT = "cartoon characters"
EXTRA_CLIPS = ["wave", "dance"]             # on top of the default pack (idle, walk, run, jump)
SHOW_CLIPS = ["Idle", "Walk", "Run", "Jump", "Wave", "Dance"]
VIEW = {"width": 1280, "height": 720}
SCALE = 1.5                                  # -> 1920 x 1080
W, H, FPS = 1920, 1080, 30
FONT = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
FONT_REG = "/System/Library/Fonts/Supplemental/Arial.ttf"
BG = "#16181d"

# scene -> caption(s) (several share the scene in turn), and how to fit it: None real time, "xN" a fixed
# speed-up (only if the stretch is long), or a number of seconds to squeeze it into.
SCENES = [
    ("style", "Describe el estilo artístico que buscas", None),
    ("search", "Modo demo: una búsqueda real grabada, sin llamadas a Claude", 3.0),
    ("results", ["Cada modelo tiene una puntuación de estilo (0-10) y el motivo",
                 "Autor, licencia y número de caras, con enlace a la fuente"], None),
    ("licenses", "", 5.0),                       # caption from PLANS
    ("filters", "Filtra por puntuación mínima y por fuente", None),
    ("favourites", "Guarda favoritos entre búsquedas", None),
    ("export", "Exporta favoritos a CSV, con la línea de créditos", None),
    ("animate", "Animate: elige los clips del personaje", None),
    ("rigging", "Blender monta el esqueleto Rigify y aplica los clips", "x2"),
    ("viewer", ["Visor 3D: cambia entre clips (idle, walk, run, jump, wave, dance)",
                "Un GLB con todos los clips, listo para el prototipo"], None),
    ("fixrig", "Fix rig: arrastra una articulación si no está en su sitio", 9.0),
]

CURSOR_JS = r"""
(() => {
  const add = () => {
    if (document.getElementById('__cur')) return;
    const c = document.createElement('div');
    c.id = '__cur';
    c.innerHTML = '<svg width="24" height="24" viewBox="0 0 24 24"><path d="M4 2l15 11-6.5 1.2L16 21l-3 1.4-3.4-6.6L4 20z" fill="#fff" stroke="#111" stroke-width="1.4" stroke-linejoin="round"/></svg>';
    Object.assign(c.style, {position: 'fixed', left: '-50px', top: '-50px', zIndex: 2147483647, pointerEvents: 'none',
      transform: 'translate(-3px,-2px)', filter: 'drop-shadow(0 2px 3px rgba(0,0,0,.45))'});
    document.documentElement.appendChild(c);
    addEventListener('mousemove', e => { c.style.left = e.clientX + 'px'; c.style.top = e.clientY + 'px'; }, true);
    addEventListener('mousedown', e => {
      const r = document.createElement('div');
      Object.assign(r.style, {position: 'fixed', left: e.clientX - 16 + 'px', top: e.clientY - 16 + 'px', width: '32px', height: '32px',
        borderRadius: '50%', border: '3px solid #ffd43b', zIndex: 2147483646, pointerEvents: 'none',
        transition: 'transform .45s ease-out, opacity .45s ease-out'});
      document.documentElement.appendChild(r);
      requestAnimationFrame(() => { r.style.transform = 'scale(1.8)'; r.style.opacity = '0'; });
      setTimeout(() => r.remove(), 500);
    }, true);
  };
  document.readyState === 'loading' ? addEventListener('DOMContentLoaded', add) : add();
})();
"""


def ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for p in sorted((Path.home() / "Library/Caches/ms-playwright").glob("ffmpeg-*/ffmpeg*")):
        return str(p)
    raise SystemExit("ffmpeg not found: install it (brew install ffmpeg) or put it on PATH")


def run(args):
    subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


# ---------------------------------------------------------------- recording

class Cast:
    """Chrome's screencast: every repainted frame as a JPEG with its time."""
    def __init__(self, ctx, page, folder: Path):
        self.folder, self.frames = folder, []
        folder.mkdir(parents=True, exist_ok=True)
        self.cdp = ctx.new_cdp_session(page)
        self.cdp.on("Page.screencastFrame", self._frame)
        self.cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92, "maxWidth": W, "maxHeight": H})

    def _frame(self, f):
        path = self.folder / f"{len(self.frames):06d}.jpg"
        path.write_bytes(base64.b64decode(f["data"]))
        self.frames.append((f["metadata"]["timestamp"], path))
        try:
            self.cdp.send("Page.screencastFrameAck", {"sessionId": f["sessionId"]})
        except Exception:
            pass

    def stop(self, out_mp4: Path, t0: float):
        self.cdp.send("Page.stopScreencast")
        fr = self.frames
        lines = ["ffconcat version 1.0", f"file '{fr[0][1].resolve()}'", f"duration {max(0.001, fr[0][0] - t0):.4f}"]
        for (t, p), (t2, _) in zip(fr, fr[1:] + [(fr[-1][0] + 0.5, None)]):   # each frame lasts until the next
            lines += [f"file '{p.resolve()}'", f"duration {max(0.001, t2 - t):.4f}"]
        lst = self.folder / "list.ffconcat"
        lst.write_text("\n".join(lines) + "\n")
        run(["-f", "concat", "-safe", "0", "-i", str(lst), "-vf", f"fps={FPS},scale={W}:{H}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16", "-preset", "medium", str(out_mp4)])


class Take:
    def __init__(self, page):
        self.page, self.t0, self.marks, self.xy = page, time.time(), [], (VIEW["width"] / 2, VIEW["height"] / 2)
        page.mouse.move(*self.xy)

    def mark(self, name, *zoom):
        """A scene starts now. `zoom`: elements the edit punches in on during it."""
        t = round(time.time() - self.t0, 2)
        self.marks.append({"scene": name, "t": t})
        print(f"{t:7.1f}s  {name}", flush=True)
        if zoom:
            self.zoom(*zoom)

    def zoom(self, *sel):
        """Punch in on these elements (their union, in video pixels) for the current scene."""
        boxes = [b for b in (self.page.locator(z).first.bounding_box() for z in sel) if b]
        if boxes:
            x0, y0 = min(b["x"] for b in boxes), min(b["y"] for b in boxes)
            x1, y1 = max(b["x"] + b["width"] for b in boxes), max(b["y"] + b["height"] for b in boxes)
            self.marks[-1]["zoom"] = [round(v * SCALE) for v in (x0, y0, x1 - x0, y1 - y0)]

    def pause(self, s):
        self.page.wait_for_timeout(int(s * 1000))

    def glide(self, x, y):
        x0, y0 = self.xy
        steps = max(12, int(math.hypot(x - x0, y - y0) / 12))
        for i in range(1, steps + 1):
            u = i / steps
            e = u * u * (3 - 2 * u)
            self.page.mouse.move(x0 + (x - x0) * e, y0 + (y - y0) * e)
            self.page.wait_for_timeout(12)
        self.xy = (x, y)

    def to(self, loc, click=True, dx=0.5, dy=0.5):
        loc.scroll_into_view_if_needed()
        b = loc.bounding_box()
        self.glide(b["x"] + b["width"] * dx, b["y"] + b["height"] * dy)
        self.pause(0.2)
        if click:
            self.page.mouse.click(*self.xy)
            self.pause(0.3)

    def ripple(self):
        """The click ripple without a real click (for a <select>, whose native popup isn't recorded)."""
        self.page.evaluate("([x, y]) => window.dispatchEvent(new MouseEvent('mousedown', {clientX: x, clientY: y}))",
                           list(self.xy))

    def type(self, loc, text, delay=24):
        self.to(loc)
        self.page.keyboard.type(text, delay=delay)


def wait_search(page):
    page.wait_for_function("!document.getElementById('go').disabled", timeout=120_000)
    page.wait_for_selector("#grid .card", timeout=120_000)


def record(url: str, out: Path, character: str) -> dict:
    plan = PLANS[character]
    raw = out / "raw"
    shutil.rmtree(raw, ignore_errors=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(args=[f"--force-device-scale-factor={SCALE}"])
        ctx = browser.new_context(viewport=VIEW, device_scale_factor=SCALE, color_scheme="dark", accept_downloads=True)
        ctx.add_init_script(CURSOR_JS)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(url)
        page.wait_for_selector("#demobar:not([hidden])")
        page.evaluate("localStorage.clear()")
        page.reload()
        page.wait_for_selector("#demobar:not([hidden])")
        take = Take(page)
        cast = Cast(ctx, page, raw)
        take.pause(1.2)

        # 1) style -> search
        take.mark("style")
        take.type(page.locator("#desc"), STYLE)
        take.pause(0.3)
        take.type(page.locator("#subject"), SUBJECT)
        take.pause(0.5)
        take.mark("search")
        take.to(page.locator("#go"))
        wait_search(page)
        take.pause(1.5)                                   # thumbnails

        # 2) results: score and reason on a card, a short look down the grid
        take.mark("results")
        first = page.locator("#grid .card").first
        take.to(first.locator(".score"), click=False)
        take.pause(1.2)
        take.to(first.locator(".reason"), click=False)
        take.pause(1.5)
        take.to(first.locator(".facts"), click=False)
        take.pause(1.0)
        take.glide(VIEW["width"] * 0.65, VIEW["height"] * 0.55)
        for _ in range(2):
            page.mouse.wheel(0, 260)
            take.pause(0.9)
        page.mouse.wheel(0, -2000)
        take.pause(0.6)

        # 3) licences: CC0 only, search again
        take.mark("licenses")
        for v in plan["untick"]:
            take.to(page.locator(f'#side input[value="{v}"]'))
            take.pause(0.3)
        take.to(page.locator("#go"))
        page.wait_for_timeout(300)
        wait_search(page)
        take.pause(1.5)
        take.to(page.locator("#count"), click=False)
        take.pause(1.0)

        # 4) min score and source filters
        take.mark("filters")
        rng = page.locator("#min")
        b = rng.bounding_box()
        at = lambda v: (b["x"] + 8 + (b["width"] - 16) * v / 10, b["y"] + b["height"] / 2)
        take.glide(*at(5))
        page.mouse.down()
        for v in (5.5, 6, 6.5, 7, 6.5, 6):                # up to 7 and back to 6: the grid follows
            x, y = at(v)
            page.mouse.move(x, y, steps=6)
            take.xy = (x, y)
            take.pause(0.35)
        page.mouse.up()
        for _ in range(10):                               # the count text beside it can shift the slider while
            v = int(page.eval_on_selector("#min", "e => e.value"))   # dragging: settle on 6 with the keyboard
            if v == 6:
                break
            page.keyboard.press("ArrowLeft" if v > 6 else "ArrowRight")
            take.pause(0.25)
        take.pause(1.0)
        take.to(page.locator("#srcfilter"), click=False)
        take.ripple()
        page.select_option("#srcfilter", plan["source"])
        take.pause(1.8)

        # 5) favourites + CSV
        take.mark("favourites")
        for uid in (character, plan["second"]):
            card = page.locator(f'#grid .card[data-uid="{uid}"]')
            take.to(card.locator("[data-fav]"))
            take.pause(0.6)
        take.to(page.locator('.tabs [data-tab="favs"]'))
        take.pause(1.6)
        take.mark("export")
        with page.expect_download() as dl:
            take.to(page.locator("#favexport"))
        csv_text = Path(dl.value.path()).read_text(encoding="utf-8")
        take.pause(1.2)
        take.mark("csv")                                  # the edit shows the CSV here
        take.pause(0.5)

        # 6) Animate the demo character
        take.mark("animate")
        take.to(page.locator('.tabs [data-tab="results"]'))
        take.pause(0.8)
        card = page.locator(f'#grid .card[data-uid="{character}"]')
        take.to(card.locator(".name"), click=False)
        take.pause(0.6)
        take.to(card.locator("[data-anim]"))
        page.wait_for_selector("#anim[open]")
        take.pause(1.0)
        for c in EXTRA_CLIPS:
            box = page.locator(f'#aclips [data-aclip="{c}"]')
            if box.count() and not box.is_checked():
                take.to(box)
        take.pause(0.6)
        take.to(page.locator("#astart"))
        page.wait_for_selector("#drawer.open")
        take.mark("rigging", "#drawer header", "#dlog")
        take.glide(VIEW["width"] * 0.8, VIEW["height"] * 0.3)
        page.wait_for_selector("#vctl:not([hidden])", timeout=10 * 60_000)
        page.wait_for_selector("#clips button", timeout=60_000)
        take.pause(1.5)

        # 7) viewer: switch clips, orbit a little
        take.mark("viewer", "#stage", "#vctl")

        def orbit(dx):
            b = page.locator("#stage").bounding_box()
            x, y = b["x"] + b["width"] / 2, b["y"] + b["height"] * 0.45
            take.glide(x, y)
            page.mouse.down()
            for i in range(1, 31):
                page.mouse.move(x + dx * i / 30, y + dx * 0.06 * i / 30)
                page.wait_for_timeout(25)
            page.mouse.up()
            take.xy = (x + dx, y + dx * 0.06)

        for k, name in enumerate(SHOW_CLIPS):
            btn = page.locator(f"#clips button:text-is('{name}')")
            if btn.count():
                take.to(btn.first)
                take.pause(1.3)
                if k in (1, 3):
                    orbit(110 if k == 1 else -110)
                    take.pause(0.8)
        take.pause(0.5)

        # 8) Fix rig: the joint editor; one marker dragged a little and back, closed without saving
        take.mark("fixrig")
        take.to(page.locator("#fixrig"))
        page.wait_for_selector("#rigedit:not([hidden]) .mk", timeout=60_000)
        take.zoom("#rigstage")
        take.pause(1.2)
        for key, moves in (("lelbow", ((14, 9), (6, 3), (0, 0))), ("rknee", ((-10, 7), (-3, 2), (0, 0)))):
            mk = page.locator(f'#rigstage .mk[data-k="{key}"]')
            if not mk.count():
                continue
            b = mk.bounding_box()
            cx, cy = b["x"] + b["width"] / 2, b["y"] + b["height"] / 2
            take.glide(cx, cy)
            page.mouse.down()
            for dx, dy in moves:                      # the magnifier shows the joint while it moves
                x0, y0 = take.xy
                for k in range(1, 13):
                    page.mouse.move(x0 + (cx + dx - x0) * k / 12, y0 + (cy + dy - y0) * k / 12)
                    page.wait_for_timeout(30)
                take.xy = (cx + dx, cy + dy)
                take.pause(0.4)
            page.mouse.up()
            take.pause(0.5)
        take.to(page.locator("#rigcancel"))
        take.pause(1.0)
        take.mark("end")
        take.pause(0.3)

        dst = out / "take.mp4"
        cast.stop(dst, take.t0)
        ctx.close()
        browser.close()
    if errors:
        print("page errors:", errors, file=sys.stderr)
    m = {"video": str(dst), "marks": take.marks, "csv": csv_text, "licenses_caption": plan["caption"]}
    (out / "marks.json").write_text(json.dumps(m, indent=1, ensure_ascii=False))
    return m


# ---------------------------------------------------------------- editing

def font(path, size):
    from PIL import ImageFont
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default(size)


def overlay_png(path: Path, text: str, tag: str = ""):
    """Transparent full frame: the caption on a dark band at the bottom; a sped-up stretch gets a badge."""
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    if text:
        d.rectangle((0, H - 120, W, H), fill=(0, 0, 0, 170))
        size = 42
        while True:
            f = font(FONT, size)
            tw = d.textlength(text, font=f)
            if tw <= W - 140 or size <= 26:
                break
            size -= 2
        d.text(((W - tw) / 2, H - 60 - size * 0.55), text, font=f, fill="white")
    if tag:
        label = f"{tag}× velocidad"
        f = font(FONT, 38)
        tw = d.textlength(label, font=f)
        bw, h = tw + 120, 68
        x0, y0 = W - bw - 40, 40
        ink = (20, 20, 24)
        d.rounded_rectangle((x0, y0, x0 + bw, y0 + h), 34, fill=(255, 212, 59, 235))
        ix, iy, th = x0 + 28, y0 + h / 2, 15
        for k in range(2):
            a = ix + k * 22
            d.polygon([(a, iy - th), (a + 22, iy), (a, iy + th)], fill=ink)
        d.text((ix + 60, y0 + 13), label, font=f, fill=ink)
    im.save(path)


def card(path: Path, title: str, sub: str, secs: float):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    f = font(FONT, 120)
    d.text(((W - d.textlength(title, font=f)) / 2, H / 2 - 130), title, font=f, fill="white")
    if sub:
        f = font(FONT_REG, 44)
        d.text(((W - d.textlength(sub, font=f)) / 2, H / 2 + 40), sub, font=f, fill=(184, 188, 198))
    png = path.with_suffix(".png")
    im.save(png)
    still(png, path, secs, fade=True)


def still(png: Path, path: Path, secs: float, fade=False):
    vf = f"fade=in:st=0:d=0.4,fade=out:st={secs - 0.4}:d=0.4," if fade else ""
    run(["-loop", "1", "-framerate", str(FPS), "-t", f"{secs}", "-i", str(png), "-vf", f"{vf}format=yuv420p",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-r", str(FPS), str(path)])


def csv_card(path: Path, text: str, secs: float):
    """The exported CSV, opened as a table: what the team takes away for the credits."""
    from PIL import Image, ImageDraw
    rows = list(csv.reader(io.StringIO(text)))
    head, body = rows[0], rows[1:]
    cols = [c for c in ("name", "author", "source", "license", "credit_required", "credit_line") if c in head]
    widths = {"name": 330, "author": 230, "source": 170, "license": 150, "credit_required": 210, "credit_line": 640}
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    ft = font(FONT, 46)
    d.text((80, 110), "stylematch-favourites.csv", font=ft, fill="white")
    fh, fr = font(FONT, 26), font(FONT_REG, 25)
    x0, y = 80, 230
    total = sum(widths[c] for c in cols)
    d.rectangle((x0 - 16, y - 14, x0 + total, y + 44), fill=(44, 48, 58))
    x = x0
    for c in cols:
        d.text((x, y), c, font=fh, fill=(255, 212, 59))
        x += widths[c]
    y += 70
    for r in body[:8]:
        rec = dict(zip(head, r))
        x = x0
        for c in cols:
            v, w = rec.get(c, ""), widths[c] - 24
            while v and d.textlength(v, font=fr) > w:
                v = v[:-2] + "…" if not v.endswith("…") else v[:-2] + "…"
            d.text((x, y), v, font=fr, fill="white")
            x += widths[c]
        d.line((x0 - 16, y + 46, x0 + total, y + 46), fill=(60, 64, 74), width=2)
        y += 66
    png = path.with_suffix(".base.png")
    im.save(png)
    ov = path.with_suffix(".ov.png")
    overlay_png(ov, "El CSV: nombre, autor, fuente, licencia y la línea de créditos")
    Image.alpha_composite(im.convert("RGBA"), Image.open(ov)).convert("RGB").save(png)
    still(png, path, secs)


def punch_in(box, pad=0.05, smallest=0.42):
    """A crop around `box` (x, y, w, h in video pixels) with the frame's shape, padded, at least `smallest` of
    the frame, inside it, and with the box above the caption band."""
    x, y, w, h = box
    band = 120 / H
    ch = min(H, max(h * (1 + 2 * pad) / (1 - band), w * (1 + 2 * pad) * H / W, H * smallest))
    cw = ch * W / H
    x0 = min(max(x + w / 2 - cw / 2, 0), W - cw)
    y0 = min(max(y - h * pad - (ch * (1 - band) - h * (1 + 2 * pad)) / 2, 0), H - ch)
    ev = lambda v: int(v) // 2 * 2
    return f"crop={ev(cw)}:{ev(ch)}:{ev(x0)}:{ev(y0)},scale={W}:{H}:flags=lanczos,"


def cut(src: str, path: Path, t0: float, t1: float, text: str, fit, zoom=None) -> float:
    dur = t1 - t0
    if isinstance(fit, str):
        k = float(fit[1:])
        speed = k if dur > 3 * k else 1.0
    else:
        speed = dur / fit if fit and dur > fit else 1.0
    png = path.with_suffix(".png")
    overlay_png(png, text, f"{round(speed)}" if speed > 1.5 else "")
    vf = f"{punch_in(zoom) if zoom else ''}setpts=(PTS-STARTPTS)/{speed:.4f},fps={FPS}"
    run(["-ss", f"{t0:.2f}", "-to", f"{t1:.2f}", "-i", src, "-i", str(png), "-an",
         "-filter_complex", f"[0:v]{vf}[v];[v][1:v]overlay=0:0", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-crf", "18", "-r", str(FPS), str(path)])
    return dur / speed


def edit(m: dict, out: Path, video: Path) -> float:
    t = {x["scene"]: x["t"] for x in m["marks"]}
    zoom = {x["scene"]: x["zoom"] for x in m["marks"] if x.get("zoom")}
    order = [x["scene"] for x in m["marks"]]
    after = dict(zip(order, order[1:]))
    parts = out / "parts"
    shutil.rmtree(parts, ignore_errors=True)
    parts.mkdir(parents=True)
    seq = [parts / "00_title.mp4"]
    card(seq[0], "StyleMatch Lite", "Modelos 3D en tu estilo, listos para prototipar y animar", 3.5)
    total = 3.5
    for k, (s, text, fit) in enumerate(SCENES, 1):
        if s == "licenses":
            text = m.get("licenses_caption", text)
        e = after.get(s)
        if s not in t or e not in t or t[e] <= t[s]:
            continue
        texts = text if isinstance(text, list) else [text]
        step = (t[e] - t[s]) / len(texts)
        for j, tx in enumerate(texts):
            p = parts / f"{k:02d}{chr(97 + j)}_{s}.mp4"
            total += cut(m["video"], p, t[s] + j * step, t[s] + (j + 1) * step, tx, fit, zoom.get(s))
            seq.append(p)
        if s == "export" and m.get("csv"):
            p = parts / f"{k:02d}z_csv.mp4"
            csv_card(p, m["csv"], 4.0)
            seq.append(p)
            total += 4.0
    end = parts / "99_end.mp4"
    card(end, "StyleMatch Lite", "Búsqueda por estilo + rig y animación con Blender", 3.5)
    seq.append(end)
    total += 3.5
    lst = parts / "list.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in seq))
    video.parent.mkdir(parents=True, exist_ok=True)
    run(["-f", "concat", "-safe", "0", "-i", str(lst), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "21",
         "-preset", "slow", "-r", str(FPS), "-movflags", "+faststart", str(video)])
    return total


def frames(video: Path, folder: Path, at: dict[str, float]):
    folder.mkdir(parents=True, exist_ok=True)
    for name, sec in at.items():
        run(["-ss", f"{sec:.2f}", "-i", str(video), "-frames:v", "1", str(folder / f"{name}.png")])


# ---------------------------------------------------------------- server

def start_server(port: int, data_dir: Path, extra: str | None) -> subprocess.Popen:
    env = dict(os.environ, PORT=str(port), STYLEMATCH_DATA_DIR=str(data_dir), STYLEMATCH_DEMO="1")
    env.pop("STYLEMATCH_DEMO_EXTRA", None)
    if extra:
        env["STYLEMATCH_DEMO_EXTRA"] = str(Path(extra).expanduser().resolve())
    proc = subprocess.Popen([sys.executable, "-u", str(ROOT / "server.py"), "--demo"], cwd=ROOT, env=env,
                            stdout=open(data_dir / "server.log", "w"), stderr=subprocess.STDOUT)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://localhost:{port}/api/config", timeout=1)
            return proc
        except OSError:
            if proc.poll() is not None:
                raise SystemExit(f"the demo server exited: see {data_dir / 'server.log'}")
            time.sleep(0.2)
    proc.terminate()
    raise SystemExit("the demo server didn't start")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--video", default=str(ROOT / "entregas" / "video" / "stylematch-lite-demo.mp4"))
    ap.add_argument("--frames", default=None, help="folder for a few representative PNG frames "
                                                   "(default: frames/ next to the video)")
    ap.add_argument("--work", default=None, help="working folder for the raw take and parts (default: a temp dir)")
    ap.add_argument("--character", default=SKULL, choices=sorted(PLANS), help="the demo character to animate")
    ap.add_argument("--extra-characters", help="local folder of extra demo characters (STYLEMATCH_DEMO_EXTRA); "
                                               "needed for the skull, which may not be redistributed")
    ap.add_argument("--edit-only", action="store_true", help="re-cut the last take in --work without recording")
    a = ap.parse_args()
    work = Path(a.work or tempfile.mkdtemp(prefix="stylematch-video-"))
    work.mkdir(parents=True, exist_ok=True)
    video = Path(a.video)
    if a.edit_only:
        m = json.loads((work / "marks.json").read_text())
    else:
        data = Path(tempfile.mkdtemp(prefix="stylematch-demo-data-"))
        server = start_server(a.port, data, a.extra_characters)
        try:
            cfg = json.load(urllib.request.urlopen(f"http://localhost:{a.port}/api/config", timeout=5))
            name = next((c["name"] for c in json.load(open(ROOT / "demo" / "search.json"))["summary"]["results"]
                         if c["uid"] == a.character), a.character)
            if name not in (cfg.get("demo") or {}).get("characters", []):
                raise SystemExit(f"{name} isn't a demo character here: pass --extra-characters (see --help)")
            m = record(f"http://localhost:{a.port}", work, a.character)
        finally:
            server.terminate()
            server.wait(timeout=10)
            shutil.rmtree(data, ignore_errors=True)
    total = edit(m, work, video)
    # representative frames: results, CSV, viewer, finger editor (times on the edited video)
    durs = []
    for p in sorted((work / "parts").glob("*.mp4")):
        d = float(subprocess.run([shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_entries",
                                  "format=duration", "-of", "csv=p=0", str(p)], capture_output=True, text=True)
                  .stdout.strip() or 0)
        durs.append((p.stem, d))
    starts, acc = {}, 0.0
    for name, d in durs:
        starts[name] = (acc, d)
        acc += d
    pick = {"01_resultados": ("03a_results", 0.3), "02_csv": ("07z_csv", 0.5), "03_visor": ("10b_viewer", 0.6),
            "04_fix_rig": ("11a_fixrig", 0.6)}
    at = {k: starts[v][0] + starts[v][1] * f for k, (v, f) in pick.items() if v in starts}
    frames(video, Path(a.frames) if a.frames else video.parent / "frames", at)
    print(f"VIDEO {video}  ~{total:.0f} s  {video.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
