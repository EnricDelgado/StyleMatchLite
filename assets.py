"""Download a chosen model and prepare it for rigging (Blender, headless)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.request
import zipfile
from pathlib import Path

import sources

ROOT = Path(__file__).parent
WORK = sources.DATA_DIR / "work"
BLENDER = os.environ.get("BLENDER_BIN", "/Applications/Blender.app/Contents/MacOS/Blender")


def blender(script: str, *args: str, timeout: int = 600) -> str:
    if not Path(BLENDER).exists():
        raise RuntimeError("Blender not found. Install it or set BLENDER_BIN.")
    proc = subprocess.run(
        [BLENDER, "-b", "--factory-startup", "-P", str(ROOT / "blender" / script), "--", *args],
        capture_output=True, text=True, timeout=timeout,
    )
    if proc.returncode != 0 or "Traceback" in proc.stderr + proc.stdout:
        tail = (proc.stdout + proc.stderr)[-1500:]
        raise RuntimeError(f"Blender {script} failed:\n{tail}")
    return proc.stdout


def _download(url: str, dest: Path, headers: dict | None = None) -> Path:
    req = urllib.request.Request(url, headers={"User-Agent": sources.USER_AGENT, **(headers or {})})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)
    return dest


def _safe_extract(zip_path: Path, dest: Path) -> None:
    with zipfile.ZipFile(zip_path) as z:
        root = dest.resolve()
        for member in z.namelist():
            target = (dest / member).resolve()
            if target != root and not target.is_relative_to(root):
                raise RuntimeError(f"unsafe path in archive: {member}")
        z.extractall(dest)


def sketchfab_token() -> str | None:
    return os.environ.get("SKETCHFAB_API_TOKEN") or None


def fetch_model(cand: dict, job_dir: Path) -> Path:
    """Download the model file for a candidate; returns the path to a .glb/.gltf/.fbx/.obj."""
    src = cand["source"]
    raw = job_dir / "source"
    raw.mkdir(parents=True, exist_ok=True)
    if src == "polypizza":
        if not cand.get("download"):
            raise RuntimeError("Poly Pizza gave no download link for this model.")
        return _download(cand["download"], raw / "model.glb")
    if src == "sketchfab":
        token = sketchfab_token()
        if not token:
            raise RuntimeError("Downloading from Sketchfab needs SKETCHFAB_API_TOKEN (free, from your Sketchfab account settings).")
        uid = cand["uid"].split(":", 1)[1]
        info = sources.get_json(f"https://api.sketchfab.com/v3/models/{uid}/download",
                                headers={"Authorization": f"Token {token}"})
        url = (info.get("glb") or {}).get("url") or (info.get("gltf") or {}).get("url")
        if not url:
            raise RuntimeError("Sketchfab returned no glTF download for this model.")
        if (info.get("glb") or {}).get("url"):
            return _download(url, raw / "model.glb")
        _download(url, raw / "model.zip")
        _safe_extract(raw / "model.zip", raw / "gltf")
        found = sorted((raw / "gltf").rglob("*.gltf")) + sorted((raw / "gltf").rglob("*.glb"))
        if not found:
            raise RuntimeError("No glTF file inside the Sketchfab download.")
        return found[0]
    raise RuntimeError(f"Animating models from {cand['source_label']} isn't supported.")


def prepare(model_path: Path, job_dir: Path, extra_yaw: float = 0.0, roll: float = 0.0) -> dict:
    fbx, png = job_dir / "character.fbx", job_dir / "front.png"
    blender("prepare.py", str(model_path), str(fbx), str(png), str(extra_yaw), str(roll))
    meta = json.loads(fbx.with_suffix(".json").read_text())
    return {**meta, "fbx": fbx, "preview_png": png}
