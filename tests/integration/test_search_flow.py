"""The whole search as server.py runs it (pipeline.run / pipeline.more / pipeline.judge), with the fake Claude and
the recorded source APIs: brief -> search on every chosen source -> licence filter -> shortlist -> scoring ->
IP flags -> summary the page shows. Priority 1."""

from __future__ import annotations

import json

import pytest

import pipeline
from qa_support import data_url


def job(**over):
    j = {"description": "chunky low poly toy characters", "subject": "heroes", "images": [], "licenses": [],
         "sources": [], "max_faces": None, "max_candidates": 72, "pages": 1}
    j.update(over)
    return j


@pytest.fixture
def all_sources(monkeypatch, fake_http, fake_claude):
    monkeypatch.setenv("POLYPIZZA_API_KEY", "test-key")
    return fake_http


def test_full_search_returns_scored_allowed_results(all_sources, fake_claude):
    logs = []
    out = pipeline.run(job(), logs.append)
    res = out["results"]
    assert res and all(r["license"] in pipeline.ALLOWED_LICENSES for r in res)
    assert {r["source"] for r in res} == {"sketchfab", "polypizza", "polyhaven"}
    assert out["brief"]["style_name"] == "Chunky Toy Low Poly"
    assert out["brief"]["sources_searched"] == ["Sketchfab", "Poly Pizza", "Poly Haven"]
    assert out["pool_size"] == sum(out["pool_counts"].values())
    assert out["shortlisted"] == len(res) + out["no_thumbnail"] + out["unscored"]
    assert fake_claude.count("brief") == 1 and fake_claude.count("scores") >= 1
    assert logs[0] == "Analyzing the style with Claude…" and logs[-1].startswith("Done:")


def test_no_forbidden_licence_reaches_the_results(all_sources):
    uids = {r["uid"] for r in pipeline.run(job(), lambda *_: None)["results"]}
    forbidden = {"sketchfab:sf0004", "sketchfab:sf0005", "sketchfab:sf0006", "sketchfab:sf0007", "sketchfab:sf0008",
                 "polypizza:pp003", "polypizza:pp005"}
    assert not uids & forbidden


def test_fan_art_is_flagged_and_sorted_last(all_sources):
    out = pipeline.run(job(pages=2), lambda *_: None)      # the fan art is on Sketchfab's page 2
    flagged = [r for r in out["results"] if r["ip_risk"]]
    assert [r["uid"] for r in flagged] == ["sketchfab:sf0011"] and out["ip_flagged"] == 1
    assert out["results"][-1]["uid"] == "sketchfab:sf0011"       # despite scoring 9 and being the most popular
    scores = [r["score"] for r in out["results"] if not r["ip_risk"]]
    assert scores == sorted(scores, reverse=True)


def test_models_without_thumbnail_are_counted_not_shown(all_sources):
    out = pipeline.run(job(), lambda *_: None)
    # sf0003 has no thumbnail: shortlist drops it before scoring
    assert "sketchfab:sf0003" not in {r["uid"] for r in out["results"]}


def test_claude_can_skip_a_source_that_does_not_fit(all_sources, fake_claude):
    fake_claude.scenario = "props"
    logs = []
    out = pipeline.run(job(subject="barrels"), logs.append)
    assert out["brief"]["sources_searched"] == ["Sketchfab", "Poly Pizza"]
    assert not all_sources.urls("polyhaven")
    assert any("skipped as a poor style fit: Poly Haven" in l for l in logs)
    assert out["brief"]["is_character"] is False


def test_sources_the_user_unticked_are_not_searched(all_sources):
    pipeline.run(job(sources=["polyhaven"]), lambda *_: None)
    assert all_sources.urls("polyhaven") and not all_sources.urls("sketchfab") and not all_sources.urls("poly.pizza")


def test_polypizza_without_key_is_not_offered_to_claude(fake_http, fake_claude):
    pipeline.run(job(), lambda *_: None)
    enum = fake_claude.calls[0][2]["properties"]["sources"]["items"]["enum"]
    assert enum == ["sketchfab", "polyhaven"] and not fake_http.urls("poly.pizza")


def test_only_unavailable_sources_is_a_clear_error(fake_http, fake_claude):
    with pytest.raises(RuntimeError, match="POLYPIZZA_API_KEY"):
        pipeline.run(job(sources=["polypizza"]), lambda *_: None)
    assert fake_claude.calls == []        # fails before spending a Claude call


def test_face_limit_and_licence_choice_reach_every_source(all_sources):
    pipeline.run(job(licenses=["cc0"], max_faces=1000), lambda *_: None)
    sf = all_sources.urls("sketchfab.com/v3/search?")
    assert sf and all("license=cc0" in u and "max_face_count=1000" in u for u in sf)
    assert all("License=1" in u for u in all_sources.urls("poly.pizza"))


def test_reference_images_reach_brief_and_scoring(all_sources, fake_claude):
    pipeline.run(job(images=[data_url()], description=""), lambda *_: None)
    brief_content = fake_claude.calls[0][1]
    assert brief_content[0]["type"] == "image"
    score_content = next(c for k, c, _ in fake_claude.calls if k == "scores")
    assert score_content[0]["text"] == "STYLE REFERENCES:"


def test_max_candidates_limits_scoring(all_sources):
    out = pipeline.run(job(max_candidates=3), lambda *_: None)
    # remaining = models that "score more" can still score: not the 3 tried, not sf0003 (no thumbnail; BUG-04)
    assert out["shortlisted"] == 3 and out["remaining"] == out["pool_size"] - 3 - 1


def test_score_more_continues_down_the_same_list(all_sources, fake_claude):
    first = pipeline.run(job(max_candidates=3), lambda *_: None)
    briefs = fake_claude.count("brief")
    more = pipeline.more({"pool_id": first["pool_id"], "n": 4}, lambda *_: None)
    assert fake_claude.count("brief") == briefs          # no new brief, no new search
    assert not {r["uid"] for r in more["results"]} & {r["uid"] for r in first["results"]}
    assert more["remaining"] == first["remaining"] - 4 and more["pool_id"] == first["pool_id"]


def test_score_more_until_the_list_is_exhausted(all_sources):
    first = pipeline.run(job(max_candidates=3), lambda *_: None)
    pipeline.more({"pool_id": first["pool_id"], "n": 150}, lambda *_: None)
    with pytest.raises(RuntimeError, match="has been scored"):
        pipeline.more({"pool_id": first["pool_id"], "n": 10}, lambda *_: None)


@pytest.mark.bug("BUG-04")   # fixed by DEV at 10:48 (pipeline._remaining)
def test_remaining_only_counts_models_that_can_still_be_scored(all_sources):
    first = pipeline.run(job(max_candidates=72), lambda *_: None)   # every model with a thumbnail is scored
    assert first["no_thumbnail"] == 0                              # (sf0003 never reaches the shortlist)
    assert first["remaining"] == 0


def test_score_more_for_a_forgotten_search(fake_claude):
    with pytest.raises(RuntimeError, match="no longer in memory"):
        pipeline.more({"pool_id": "nope", "n": 10}, lambda *_: None)


def test_only_the_last_searches_are_kept_in_memory(all_sources, monkeypatch):
    monkeypatch.setattr(pipeline, "POOLS_KEEP", 2)
    ids = [pipeline.run(job(), lambda *_: None)["pool_id"] for _ in range(3)]
    assert list(pipeline.POOLS) == ids[1:]


def test_judging_a_result_saves_it_with_the_search(all_sources):
    out = pipeline.run(job(images=[data_url()]), lambda *_: None)
    uid = out["results"][0]["uid"]
    assert pipeline.judge(out["pool_id"], uid, "good") == {"ok": True, "judged": 1}
    saved = json.loads((pipeline.JUDGMENTS / f"{out['pool_id']}.json").read_text())
    assert saved["items"][uid]["verdict"] == "good" and saved["brief"]["style_name"]
    assert (pipeline.JUDGMENTS / saved["refs"][0]).exists()
    assert pipeline.judge(out["pool_id"], uid, None)["judged"] == 0     # clearing the verdict
    with pytest.raises(KeyError):
        pipeline.judge(out["pool_id"], "sketchfab:not-in-results", "bad")


def test_scoring_outage_leaves_a_readable_count(all_sources, fake_claude, monkeypatch):
    def down(prefix, batch, subject):
        raise RuntimeError("overloaded")
    monkeypatch.setattr(pipeline, "_score_batch", down)
    logs = []
    out = pipeline.run(job(), logs.append)
    assert out["results"] == [] and out["unscored"] == out["shortlisted"]
    assert any("not scored" in l for l in logs)


@pytest.mark.bug("BUG-04")
def test_score_more_is_offered_exactly_as_many_times_as_it_can_work(all_sources):
    """Follow 'remaining' like the page does: while it's > 0 'Score more' must succeed, and it must reach 0."""
    out = pipeline.run(job(max_candidates=3), lambda *_: None)
    rounds = 0
    while out["remaining"] > 0:
        out = pipeline.more({"pool_id": out["pool_id"], "n": 2}, lambda *_: None)
        rounds += 1
        assert rounds < 20
    assert rounds >= 1
    with pytest.raises(RuntimeError, match="has been scored"):
        pipeline.more({"pool_id": out["pool_id"], "n": 2}, lambda *_: None)
