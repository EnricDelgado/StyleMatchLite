"""Model sources. Each adapter returns normalized candidates that are free AND allowed
for commercial use in a shipped, modified game asset.

License policy (shared by every source):
  allowed : CC0, CC BY (credit the author), Sketchfab Free Standard
  excluded: anything NonCommercial, ShareAlike or NoDerivs; paid / editorial licenses
Every result's license is re-checked here, never trusted from the query filter alone.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USER_AGENT = "StyleMatchLite/1.0 (game prototyping tool; art-style asset search)"
# Where the app keeps what it writes (work/, .cache/, favourites.json, judgments/): the project folder, or
# STYLEMATCH_DATA_DIR (e.g. a temporary folder for tests).
DATA_DIR = Path(os.environ.get("STYLEMATCH_DATA_DIR") or Path(__file__).parent)
CACHE_DIR = DATA_DIR / ".cache"

CC_BY_URL = "https://creativecommons.org/licenses/by/4.0/"


def get_json(url: str, headers: dict | None = None, retries: int = 3) -> dict | list:
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (429, 502, 503) and attempt < retries - 1:
                time.sleep(2 + attempt * 3)
                continue
            raise
    raise RuntimeError("unreachable")


def credit_line(name: str, author: str, url: str, license_key: str, license_label: str) -> str:
    if license_key == "by":
        return f'"{name}" by {author} ({url}) is licensed under {license_label} ({CC_BY_URL if "4.0" in license_label or license_label == "CC Attribution" else "see model page"})'
    if license_key == "cc0":
        return f'"{name}" by {author} ({url}) - CC0, credit optional'
    return f'"{name}" by {author} ({url}) - {license_label}'


def candidate(source: str, uid: str, name: str, url: str, thumb: str | None, author: str,
              license_key: str, license_label: str, faces, popularity: int, **extra) -> dict:
    return {
        "source": source,
        "source_label": SOURCE_INFO[source]["label"],
        "uid": f"{source}:{uid}",
        "name": name or "Untitled",
        "url": url,
        "embed": None,
        "thumb": thumb,
        "thumb_small": thumb,
        "author": author or "unknown",
        "license": license_key,
        "license_label": license_label,
        "attribution_required": license_key == "by",
        "credit": credit_line(name or "Untitled", author or "unknown", url, license_key, license_label),
        "faces": faces,
        "animated": False,
        "popularity": popularity or 0,
        "queries": [],
        **extra,
    }


# ------------------------------------------------------------------ Sketchfab

SKETCHFAB_SEARCH = "https://api.sketchfab.com/v3/search"
SKETCHFAB_LICENSES = {"cc0": "CC0 Public Domain", "by": "CC Attribution", "free-st": "Free Standard"}
SKETCHFAB_BY_LABEL = {v: k for k, v in SKETCHFAB_LICENSES.items()}


def sketchfab_url(name: str | None, uid: str) -> str:
    """Model page link for credit lines. The search API's viewerUrl is often '…/3d-models/none-<uid>' (it works,
    by redirect, but looks broken in a game's credits); Sketchfab's own pages use '<name as slug>-<uid>'."""
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return f"https://sketchfab.com/3d-models/{slug + '-' if slug else ''}{uid}"


def _sf_thumb(model: dict, target: int) -> str | None:
    imgs = (model.get("thumbnails") or {}).get("images") or []
    if not imgs:
        return None
    return min(imgs, key=lambda i: abs((i.get("width") or 0) - target))["url"]


def search_sketchfab(query: str, licenses: list[str], max_faces: int | None, pages: int) -> list[dict]:
    out = []
    for lic in licenses:
        if lic not in SKETCHFAB_LICENSES:
            continue
        params = {"type": "models", "q": query, "downloadable": "true", "license": lic, "count": 24}
        if max_faces:
            params["max_face_count"] = max_faces
        url = f"{SKETCHFAB_SEARCH}?{urllib.parse.urlencode(params)}"
        for _ in range(pages):
            data = get_json(url)
            for m in data.get("results", []):
                label = (m.get("license") or {}).get("label")
                key = SKETCHFAB_BY_LABEL.get(label)
                if not key or key not in licenses or not m.get("isDownloadable"):
                    continue
                user = m.get("user") or {}
                c = candidate(
                    "sketchfab", m["uid"], m.get("name"),
                    sketchfab_url(m.get("name"), m["uid"]),
                    _sf_thumb(m, 720), user.get("displayName") or user.get("username"),
                    key, label, m.get("faceCount"), m.get("likeCount"),
                )
                c["thumb_small"] = _sf_thumb(m, 512)
                c["embed"] = f"https://sketchfab.com/models/{m['uid']}/embed"
                c["animated"] = bool(m.get("animationCount"))
                out.append(c)
            url = data.get("next")
            if not url:
                break
    return out


# ------------------------------------------------------------------ Poly Haven
# All assets CC0. API terms: free incl. commercial, needs a unique User-Agent, and a
# visible "Powered by Poly Haven"-style credit where live API results are shown.

POLYHAVEN_API = "https://api.polyhaven.com"
_ph_assets: dict | None = None
_ph_loaded_at = 0.0


def _polyhaven_assets() -> dict:
    global _ph_assets, _ph_loaded_at
    if _ph_assets is not None and time.time() - _ph_loaded_at < 12 * 3600:
        return _ph_assets
    cache = CACHE_DIR / "polyhaven_models.json"
    if cache.exists() and time.time() - cache.stat().st_mtime < 12 * 3600:
        _ph_assets = json.loads(cache.read_text())
    else:
        _ph_assets = get_json(f"{POLYHAVEN_API}/assets?t=models")
        CACHE_DIR.mkdir(exist_ok=True)
        cache.write_text(json.dumps(_ph_assets))
    _ph_loaded_at = time.time()
    return _ph_assets


def search_polyhaven(query: str, licenses: list[str], max_faces: int | None, pages: int) -> list[dict]:
    if "cc0" not in licenses:
        return []
    assets = _polyhaven_assets()
    data = get_json(f"{POLYHAVEN_API}/search?{urllib.parse.urlencode({'q': query, 't': 'models'})}")
    out = []
    for hit in (data.get("results") or [])[: 10 * pages]:
        slug = hit.get("slug")
        a = assets.get(slug)
        if not a:
            continue
        faces = a.get("polycount")
        if max_faces and faces and faces > max_faces:
            continue
        thumb = a.get("thumbnail_url") or f"https://cdn.polyhaven.com/asset_img/thumbs/{slug}.png"
        thumb = thumb.replace("width=256", "width=512").replace("height=256", "height=512")
        out.append(candidate(
            "polyhaven", slug, a.get("name"), f"https://polyhaven.com/a/{slug}", thumb,
            ", ".join((a.get("authors") or {}).keys()), "cc0", "CC0 Public Domain",
            faces, a.get("download_count"),
        ))
    return out


# ------------------------------------------------------------------ Poly Pizza
# Low-poly models, CC0 or CC BY. Needs a free API key (POLYPIZZA_API_KEY).

POLYPIZZA_API = "https://api.poly.pizza/v1.1"
POLYPIZZA_LICENSE_PARAM = {"by": 0, "cc0": 1}


def polypizza_key() -> str | None:
    return os.environ.get("POLYPIZZA_API_KEY") or None


def _first(d: dict, *keys, default=None):
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return default


def classify_license(text: str) -> tuple[str, str] | None:
    """Map a free-text license name to an allowed key, or None if not allowed. NonCommercial, ShareAlike and
    NoDerivs are refused however they're written ("NC", "Non-Commercial", "Share Alike", "No Derivative Works")."""
    t = (text or "").upper()
    if not t.strip():
        return None
    words = re.split(r"[^A-Z0-9]+", t)
    flat = re.sub(r"[^A-Z0-9]", "", t)
    if any(bad in words for bad in ("NC", "SA", "ND")) or any(bad in flat for bad in ("NONCOMMERCIAL", "SHAREALIKE", "NODERIV")):
        return None
    if "CC0" in words or "PUBLICDOMAIN" in flat:
        return "cc0", text
    if "BY" in words or "ATTRIBUTION" in flat:
        return "by", text
    return None


def search_polypizza(query: str, licenses: list[str], max_faces: int | None, pages: int) -> list[dict]:
    key = polypizza_key()
    if not key:
        return []
    out = []
    for lic in licenses:
        if lic not in POLYPIZZA_LICENSE_PARAM:
            continue
        for page in range(pages):
            params = {"Limit": 32, "License": POLYPIZZA_LICENSE_PARAM[lic], "Page": page}
            url = f"{POLYPIZZA_API}/search/{urllib.parse.quote(query)}?{urllib.parse.urlencode(params)}"
            data = get_json(url, headers={"x-auth-token": key})
            results = data.get("results") if isinstance(data, dict) else data
            for m in results or []:
                mid = _first(m, "ID", "Id", "id")
                if not mid:
                    continue
                lic_text = _first(m, "Licence", "License", "license", default="")
                if isinstance(lic_text, dict):
                    lic_text = _first(lic_text, "Name", "name", default="")
                # The license is read from each result, never taken from the query filter: no text, no result.
                cls = classify_license(str(lic_text))
                if not cls or cls[0] not in licenses:
                    continue
                creator = m.get("Creator") or {}
                faces = _first(m, "Tri Count", "TriCount", "Triangles")
                if max_faces and isinstance(faces, int) and faces > max_faces:
                    continue
                c = candidate(
                    "polypizza", str(mid), _first(m, "Title", "Name", "title"),
                    f"https://poly.pizza/m/{mid}", _first(m, "Thumbnail", "thumbnail"),
                    _first(creator, "Username", "username", default="") if isinstance(creator, dict) else str(creator),
                    cls[0], cls[1], faces, _first(m, "Likes", "Downloads", default=0),
                )
                c["animated"] = bool(m.get("Animated"))
                c["download"] = m.get("Download")
                if cls[0] == "by" and m.get("Attribution"):
                    c["credit"] = m["Attribution"]
                out.append(c)
            if not results or len(results) < 32:
                break
    return out


# ------------------------------------------------------------------ registry

SOURCE_INFO = {
    "sketchfab": {
        "label": "Sketchfab",
        "about": "Huge catalogue of user-made models in every style, realistic to stylized; quality varies.",
        "search": search_sketchfab,
    },
    "polypizza": {
        "label": "Poly Pizza",
        "about": "Thousands of stylized low-poly game models with simple flat colours.",
        "search": search_polypizza,
    },
    "polyhaven": {
        "label": "Poly Haven",
        "about": "About 500 photorealistic, high-detail scanned/PBR models (furniture, props, nature, rocks). Realistic only.",
        "search": search_polyhaven,
    },
}


def available_sources() -> dict[str, bool]:
    return {"sketchfab": True, "polypizza": bool(polypizza_key()), "polyhaven": True}
