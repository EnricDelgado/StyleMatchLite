"""Source adapters (Sketchfab, Poly Pizza, Poly Haven) against recorded API answers (tests/data/http).
Each adapter must normalise results, re-check licences and honour the face limit. Priority 1-2."""

from __future__ import annotations

import io
import json
import urllib.error
from urllib.parse import parse_qs, urlparse

import pytest

import sources

KEYS = {"source", "source_label", "uid", "name", "url", "embed", "thumb", "thumb_small", "author", "license",
        "license_label", "attribution_required", "credit", "faces", "animated", "popularity", "queries"}


def qs(url: str) -> dict:
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


# ---------------------------------------------------------------- Sketchfab

ALL = ["cc0", "by", "free-st"]


def test_sketchfab_keeps_only_allowed_downloadable_models(fake_http):
    # The fake API ignores the licence filter and answers every query with the same mixed page; the adapter
    # keeps what is among the picked licences (BUG-02 fix), so with all three picked each query returns the
    # same three models (pipeline.search_all merges them by uid).
    out = sources.search_sketchfab("knight", ALL, None, pages=1)
    assert [c["uid"] for c in out[:3]] == ["sketchfab:sf0001", "sketchfab:sf0002", "sketchfab:sf0003"]
    assert {c["uid"] for c in out} == {"sketchfab:sf0001", "sketchfab:sf0002", "sketchfab:sf0003"}
    assert {c["license"] for c in out} == {"by", "cc0", "free-st"}
    # NonCommercial, ShareAlike, Standard, Editorial, not downloadable, no licence: all dropped
    assert not {"sf0004", "sf0005", "sf0006", "sf0007", "sf0008", "sf0009"} & {c["uid"].split(":")[1] for c in out}


def test_sketchfab_candidate_fields(fake_http):
    knight, tree, chest = sources.search_sketchfab("knight", ALL, None, pages=1)[:3]
    assert KEYS <= set(knight)
    assert knight["url"] == "https://sketchfab.com/3d-models/low-poly-knight-sf0001"
    assert knight["embed"] == "https://sketchfab.com/models/sf0001/embed"
    assert knight["thumb"].endswith("_720.jpg") and knight["thumb_small"].endswith("_720.jpg")  # 720 is nearest 512
    assert knight["author"] == "Ann Modeler" and knight["faces"] == 2400 and knight["popularity"] == 310
    assert knight["attribution_required"] and "Ann Modeler" in knight["credit"]
    assert tree["author"] == "bo" and tree["animated"] is True          # username when there's no display name
    assert chest["thumb"] is None and chest["thumb_small"] is None       # no thumbnails -> None, not a crash


def test_sketchfab_picks_the_thumbnail_closest_to_the_size_asked():
    model = {"thumbnails": {"images": [{"width": 200, "url": "a"}, {"width": 500, "url": "b"}, {"width": 1000, "url": "c"}]}}
    assert sources._sf_thumb(model, 512) == "b" and sources._sf_thumb(model, 720) == "b"
    assert sources._sf_thumb(model, 900) == "c" and sources._sf_thumb({}, 512) is None


def test_sketchfab_query_parameters(fake_http):
    sources.search_sketchfab("toy hero", ["cc0", "by"], 5000, pages=1)
    calls = [qs(u) for u in fake_http.urls("sketchfab.com/v3/search?")]
    assert [c["license"] for c in calls] == ["cc0", "by"]
    for c in calls:
        assert c["q"] == "toy hero" and c["downloadable"] == "true" and c["type"] == "models"
        assert c["max_face_count"] == "5000"


def test_sketchfab_without_face_limit_sends_none(fake_http):
    sources.search_sketchfab("x", ["by"], None, pages=1)
    assert "max_face_count" not in qs(fake_http.urls("sketchfab")[0])


@pytest.mark.bug("BUG-02")
@pytest.mark.parametrize("lic, kept", [("by", ["sketchfab:sf0001"]), ("cc0", ["sketchfab:sf0002"]),
                                       ("free-st", ["sketchfab:sf0003"])])
def test_sketchfab_keeps_only_the_licence_asked_for(fake_http, lic, kept):
    assert [c["uid"] for c in sources.search_sketchfab("x", [lic], None, pages=1)] == kept


def test_sketchfab_ignores_licences_outside_the_policy(fake_http):
    assert sources.search_sketchfab("x", ["by-nc", "editorial"], None, pages=1) == []
    assert fake_http.calls == []


def test_sketchfab_follows_next_page_and_stops_at_the_last(fake_http):
    out = sources.search_sketchfab("knight", ["by"], None, pages=3)
    assert len(fake_http.calls) == 2                       # page 2 has next = null
    assert "sketchfab:sf0010" in {c["uid"] for c in out}


def test_sketchfab_single_page_does_not_follow_next(fake_http):
    sources.search_sketchfab("knight", ["by"], None, pages=1)
    assert len(fake_http.calls) == 1


@pytest.mark.parametrize("name, uid, url", [
    ("Utensils & Clutter Props", "0428a83f", "https://sketchfab.com/3d-models/utensils-clutter-props-0428a83f"),
    (None, "abc", "https://sketchfab.com/3d-models/abc"),
    ("", "abc", "https://sketchfab.com/3d-models/abc"),
    ("  ¡Héroe!  ", "u1", "https://sketchfab.com/3d-models/h-roe-u1"),
])
def test_sketchfab_links_use_the_model_name(name, uid, url):
    assert sources.sketchfab_url(name, uid) == url


# ---------------------------------------------------------------- Poly Pizza

def test_polypizza_needs_a_key(fake_http):
    assert sources.search_polypizza("tree", ["cc0"], None, 1) == []
    assert fake_http.calls == []
    assert sources.available_sources() == {"sketchfab": True, "polypizza": False, "polyhaven": True}


def test_polypizza_sends_the_key_and_licence_param(fake_http, monkeypatch):
    monkeypatch.setenv("POLYPIZZA_API_KEY", "test-key")
    sources.search_polypizza("pine tree", ["cc0", "by"], None, 1)
    (u1, h1), (u2, _) = fake_http.calls
    assert h1["x-auth-token"] == "test-key"
    assert urlparse(u1).path.endswith("/search/pine%20tree")
    assert (qs(u1)["License"], qs(u2)["License"]) == ("1", "0") and qs(u1)["Limit"] == "32"
    assert sources.available_sources()["polypizza"] is True


def test_polypizza_normalises_results_and_rechecks_licences(fake_http, monkeypatch):
    monkeypatch.setenv("POLYPIZZA_API_KEY", "k")
    out = {c["uid"]: c for c in sources.search_polypizza("x", ["cc0", "by"], None, 1)}
    assert "polypizza:pp003" not in out      # tagged CC BY-NC by its own licence field
    assert "polypizza:pp005" not in out      # ShareAlike
    assert all(":" in uid and uid.split(":")[1] for uid in out)  # the entry without an id is skipped
    pine, robot = out["polypizza:pp001"], out["polypizza:pp002"]
    assert pine["license"] == "cc0" and pine["faces"] == 320 and pine["download"].endswith("pp001.glb")
    assert robot["license"] == "by" and robot["animated"] is True
    assert robot["credit"] == "Little Robot by lee [CC-BY] via Poly Pizza"   # the site's own attribution wins
    assert KEYS <= set(pine)


@pytest.mark.bug("BUG-02")
def test_polypizza_entry_without_licence_text_is_dropped(fake_http, monkeypatch):
    """DEV's decision for BUG-02: no licence text -> not trusted from the query filter, so left out."""
    monkeypatch.setenv("POLYPIZZA_API_KEY", "k")
    uids = {c["uid"] for c in sources.search_polypizza("x", ["cc0", "by"], None, 1)}
    assert "polypizza:pp004" not in uids


@pytest.mark.bug("BUG-02")
def test_polypizza_keeps_only_the_licence_asked_for(fake_http, monkeypatch):
    monkeypatch.setenv("POLYPIZZA_API_KEY", "k")
    assert [c["uid"] for c in sources.search_polypizza("x", ["cc0"], None, 1)] == ["polypizza:pp001"]
    assert [c["uid"] for c in sources.search_polypizza("x", ["by"], None, 1)] == ["polypizza:pp002"]


def test_polypizza_face_limit(fake_http, monkeypatch):
    monkeypatch.setenv("POLYPIZZA_API_KEY", "k")
    uids = {c["uid"] for c in sources.search_polypizza("x", ["cc0", "by"], 1000, 1)}
    assert uids == {"polypizza:pp001"}       # pp002 (CC BY, 1500 tris) is over the limit


def test_polypizza_stops_paging_when_a_page_is_short(fake_http, monkeypatch):
    monkeypatch.setenv("POLYPIZZA_API_KEY", "k")
    sources.search_polypizza("x", ["cc0"], None, pages=3)
    assert len(fake_http.calls) == 1   # 6 results < 32: no page 2


def test_polypizza_accepts_a_bare_list_answer(fake_http, monkeypatch, recorded):
    monkeypatch.setenv("POLYPIZZA_API_KEY", "k")
    fake_http.add(r"poly\.pizza", recorded("http/polypizza_search.json")["results"])
    assert {c["uid"] for c in sources.search_polypizza("x", ["cc0", "by"], None, 1)} == {"polypizza:pp001",
                                                                                         "polypizza:pp002"}


# ---------------------------------------------------------------- Poly Haven

def test_polyhaven_is_cc0_only(fake_http):
    assert sources.search_polyhaven("chair", ["by", "free-st"], None, 1) == []
    assert fake_http.calls == []


def test_polyhaven_results(fake_http):
    out = sources.search_polyhaven("chair", ["cc0"], None, 1)
    assert [c["uid"] for c in out] == ["polyhaven:wooden_chair", "polyhaven:rock_moss", "polyhaven:barrel_old"]
    chair, rock, barrel = out
    assert chair["license"] == "cc0" and not chair["attribution_required"]
    assert "width=512" in chair["thumb"] and "height=512" in chair["thumb"]   # bigger thumbnail than the API's
    assert rock["author"] == "Ann, Bo" and rock["url"] == "https://polyhaven.com/a/rock_moss"
    assert barrel["thumb"] == "https://cdn.polyhaven.com/asset_img/thumbs/barrel_old.png"
    assert barrel["author"] == "unknown"


def test_polyhaven_face_limit_keeps_unknown_polycount(fake_http):
    uids = {c["uid"] for c in sources.search_polyhaven("x", ["cc0"], 10000, 1)}
    assert uids == {"polyhaven:wooden_chair", "polyhaven:barrel_old"}


def test_polyhaven_asset_list_is_cached_on_disk_and_in_memory(fake_http):
    sources.search_polyhaven("a", ["cc0"], None, 1)
    sources.search_polyhaven("b", ["cc0"], None, 1)
    assert len(fake_http.urls("/assets")) == 1
    assert json.loads((sources.CACHE_DIR / "polyhaven_models.json").read_text())["wooden_chair"]["name"] == "Wooden Chair"
    sources._ph_assets = None                     # new process: the disk cache is used
    sources.search_polyhaven("c", ["cc0"], None, 1)
    assert len(fake_http.urls("/assets")) == 1


# ---------------------------------------------------------------- registry and HTTP helper

def test_every_source_is_registered_with_a_search_function():
    assert set(sources.SOURCE_INFO) == {"sketchfab", "polypizza", "polyhaven"}
    for info in sources.SOURCE_INFO.values():
        assert callable(info["search"]) and info["label"] and info["about"]


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def test_get_json_retries_rate_limits_then_succeeds(monkeypatch):
    answers = [urllib.error.HTTPError("u", 429, "slow down", {}, None), _Resp(b'{"ok": 1}')]
    seen = []

    def urlopen(req, timeout):
        seen.append(req)
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(sources.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    assert sources.get_json("https://api.example/x", headers={"X": "1"}) == {"ok": 1}
    assert len(seen) == 2 and seen[0].get_header("User-agent") == sources.USER_AGENT and seen[0].get_header("X") == "1"


def test_get_json_does_not_retry_client_errors(monkeypatch):
    calls = []

    def urlopen(req, timeout):
        calls.append(1)
        raise urllib.error.HTTPError("u", 401, "bad key", {}, None)
    monkeypatch.setattr(sources.urllib.request, "urlopen", urlopen)
    with pytest.raises(urllib.error.HTTPError):
        sources.get_json("https://api.example/x")
    assert len(calls) == 1


def test_get_json_gives_up_after_the_last_retry(monkeypatch):
    def urlopen(req, timeout):
        raise urllib.error.HTTPError("u", 503, "down", {}, None)
    monkeypatch.setattr(sources.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    with pytest.raises(urllib.error.HTTPError):
        sources.get_json("https://api.example/x", retries=2)
