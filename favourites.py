"""Favourite models: kept in favourites.json (git-ignored; it's the user's own list), across searches and
restarts. Each entry has what the results page needs to show the model and animate it again."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import sources

PATH = sources.DATA_DIR / "favourites.json"
MAX = 2000
_lock = threading.Lock()

# Fields kept from a search result (everything the card, the CSV export and Animate read).
FIELDS = ("uid", "source", "source_label", "name", "url", "embed", "thumb", "thumb_small", "author", "license",
          "license_label", "attribution_required", "credit", "faces", "animated", "popularity", "download",
          "score", "reason", "ip_risk", "riggable", "rig_kind", "animatable")


def _load() -> list[dict]:
    try:
        data = json.loads(PATH.read_text())
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(items: list[dict]) -> None:
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=1))
    tmp.replace(PATH)


def all_() -> list[dict]:
    with _lock:
        return _load()


def add(model: dict, style: str = "") -> list[dict]:
    if not isinstance(model, dict) or not isinstance(model.get("uid"), str) or ":" not in model["uid"]:
        raise ValueError("not a model")
    entry = {k: model.get(k) for k in FIELDS}
    entry["style"] = str(style or "")[:120]
    entry["added"] = time.strftime("%Y-%m-%d %H:%M")
    with _lock:
        items = [f for f in _load() if f.get("uid") != entry["uid"]]
        items.insert(0, entry)          # newest first
        _save(items[:MAX])
        return items[:MAX]


def remove(uid: str) -> list[dict]:
    with _lock:
        items = [f for f in _load() if f.get("uid") != uid]
        _save(items)
        return items
