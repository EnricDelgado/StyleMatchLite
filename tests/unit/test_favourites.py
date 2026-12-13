"""Favourites persistence (favourites.json): survives searches and restarts, newest first, only known fields,
never corrupted by concurrent clicks. Priority 2. The autouse app_dirs fixture points favourites.PATH into tmp."""

from __future__ import annotations

import json
import threading

import pytest

import favourites


def test_add_keeps_newest_first_and_only_known_fields(candidate):
    a = {**candidate("sketchfab:a"), "secret": "x", "queries": ["q"]}
    favourites.add(a, "Toy style")
    items = favourites.add(candidate("polypizza:b", source="polypizza"))
    assert [f["uid"] for f in items] == ["polypizza:b", "sketchfab:a"]
    assert items[1]["style"] == "Toy style" and items[0]["style"] == ""
    assert "secret" not in items[1] and "queries" not in items[1]
    assert set(items[1]) == set(favourites.FIELDS) | {"style", "added"}


def test_card_and_csv_fields_survive_the_round_trip(candidate):
    c = candidate("sketchfab:k", name="Knight", license="by", license_label="CC Attribution",
                  credit='"Knight" by Ann', faces=2400, score=9, url="https://sketchfab.com/3d-models/knight-k")
    favourites.add(c)
    saved = favourites.all_()[0]
    for k in ("name", "source_label", "author", "license_label", "attribution_required", "faces", "score", "url",
              "credit", "thumb", "embed", "ip_risk", "animatable"):
        assert saved[k] == c.get(k), k


def test_re_adding_moves_to_the_top_without_duplicating(candidate):
    favourites.add(candidate("sketchfab:a"))
    favourites.add(candidate("sketchfab:b"))
    items = favourites.add(candidate("sketchfab:a", score=3), "new style")
    assert [f["uid"] for f in items] == ["sketchfab:a", "sketchfab:b"]
    assert items[0]["score"] == 3 and items[0]["style"] == "new style"


def test_remove(candidate):
    favourites.add(candidate("sketchfab:a"))
    favourites.add(candidate("sketchfab:b"))
    assert [f["uid"] for f in favourites.remove("sketchfab:a")] == ["sketchfab:b"]
    assert [f["uid"] for f in favourites.remove("sketchfab:missing")] == ["sketchfab:b"]


def test_persisted_on_disk_as_a_json_list(candidate):
    favourites.add(candidate("sketchfab:a"))
    data = json.loads(favourites.PATH.read_text())
    assert isinstance(data, list) and data[0]["uid"] == "sketchfab:a"
    assert not favourites.PATH.with_suffix(".tmp").exists()     # written atomically (tmp file then rename)


@pytest.mark.parametrize("bad", [None, "sketchfab:a", {"name": "no uid"}, {"uid": 5}, {"uid": "no-colon"}, []])
def test_rejects_what_is_not_a_model(bad):
    with pytest.raises(ValueError):
        favourites.add(bad)
    assert favourites.all_() == []


def test_style_is_truncated(candidate):
    assert len(favourites.add(candidate(), "x" * 500)[0]["style"]) == 120


def test_added_timestamp_format(candidate):
    added = favourites.add(candidate())[0]["added"]
    assert len(added) == 16 and added[4] == "-" and added[10] == " "


@pytest.mark.parametrize("content", ["", "{not json", '{"a": 1}', "42"])
def test_missing_or_corrupt_file_reads_as_empty(content):
    assert favourites.all_() == []                 # no file yet
    favourites.PATH.write_text(content)
    assert favourites.all_() == []


def test_list_is_capped(monkeypatch, candidate):
    monkeypatch.setattr(favourites, "MAX", 3)
    for i in range(5):
        favourites.add(candidate(f"sketchfab:{i}"))
    assert [f["uid"] for f in favourites.all_()] == ["sketchfab:4", "sketchfab:3", "sketchfab:2"]


def test_concurrent_adds_are_not_lost(candidate):
    """Hearts clicked quickly arrive as parallel requests (ThreadingHTTPServer)."""
    threads = [threading.Thread(target=favourites.add, args=(candidate(f"sketchfab:{i}"),)) for i in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(favourites.all_()) == 40
