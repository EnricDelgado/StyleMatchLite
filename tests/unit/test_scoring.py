"""Search merging, shortlist and Claude's scoring (with the fake Claude): retries, clamping, IP-risk ordering and the
counts the results page shows ("N without a thumbnail, M not scored"). Priority 1."""

from __future__ import annotations

import pytest

import pipeline
from qa_support import png_bytes

BRIEF = {"style_name": "Toy", "style_summary": "Flat pastel.", "traits": ["flat"], "avoid": ["pbr"],
         "is_character": True}


def cand(uid, source="sketchfab", hits=1, pop=0, thumb="t", name=None):
    return {"uid": uid, "source": source, "queries": ["q"] * hits, "popularity": pop, "thumb_small": thumb,
            "name": name or uid, "faces": 100}


def usable(n, name="Thing"):
    return [(i, cand(f"c{i}", name=f"{name} {i}"), png_bytes()) for i in range(n)]


def answer(batch, **over):
    return [{"index": i, "score": 7, "reason": "ok", "ip_risk": False, "riggable": True, "rig_kind": "humanoid", **over}
            for i, _, _ in batch]


# ---------------------------------------------------------------- shortlist

def test_shortlist_interleaves_sources_and_drops_missing_thumbnails():
    cands = [cand(f"s{i}", pop=i) for i in range(10)] + [cand("p1", "polypizza"), cand("p2", "polypizza", thumb=None)]
    out = pipeline.shortlist(cands, 4)
    assert [c["source"] for c in out[:2]] == ["sketchfab", "polypizza"]
    assert "p2" not in {c["uid"] for c in out} and len(out) == 4
    assert out[0]["uid"] == "s9"  # most popular first within a source


def test_shortlist_ranks_query_hits_before_popularity():
    out = pipeline.shortlist([cand("popular", pop=1000), cand("relevant", hits=3, pop=1)], 2)
    assert [c["uid"] for c in out] == ["relevant", "popular"]


def test_shortlist_with_fewer_candidates_than_asked():
    assert len(pipeline.shortlist([cand("a"), cand("b", "polyhaven")], 72)) == 2
    assert pipeline.shortlist([], 10) == []


# ---------------------------------------------------------------- search_all

def test_search_all_merges_the_same_model_found_by_several_queries():
    def fake_search(q, licenses, max_faces, pages):
        return [{"uid": "sketchfab:same", "queries": [], "name": q}, {"uid": f"sketchfab:{q}", "queries": []}]
    info = {"sketchfab": {"label": "Sketchfab", "search": fake_search}}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(pipeline.sources, "SOURCE_INFO", info)
        out = pipeline.search_all(["a", "b"], ["sketchfab"], ["cc0"], None, log=lambda *_: None)
    by_uid = {c["uid"]: c for c in out}
    assert set(by_uid) == {"sketchfab:same", "sketchfab:a", "sketchfab:b"}
    assert sorted(by_uid["sketchfab:same"]["queries"]) == ["a", "b"]


def test_search_all_survives_a_failing_source_and_logs_it_at_most_twice():
    def ok(q, *a):
        return [{"uid": f"polyhaven:{q}", "queries": []}]

    def broken(q, *a):
        raise TimeoutError("read timed out")
    info = {"polyhaven": {"label": "Poly Haven", "search": ok}, "sketchfab": {"label": "Sketchfab", "search": broken}}
    logs = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(pipeline.sources, "SOURCE_INFO", info)
        out = pipeline.search_all(["a", "b", "c"], ["sketchfab", "polyhaven"], ["cc0"], None, log=logs.append)
    assert len(out) == 3
    assert len([l for l in logs if "Sketchfab search failed" in l]) == 2


def test_search_all_passes_the_filters_to_every_source(fake_http):
    pipeline.search_all(["tree"], ["sketchfab"], ["cc0"], 3000, pages=1, log=lambda *_: None)
    assert "max_face_count=3000" in fake_http.calls[0][0] and "license=cc0" in fake_http.calls[0][0]


# ---------------------------------------------------------------- scoring with Claude

def test_every_candidate_gets_scored_in_batches(fake_claude):
    out = pipeline._score_with_claude(usable(30), BRIEF, [], "", 12, lambda *_: None, {})
    assert len(out) == 30 and fake_claude.count("scores") == 3        # 12 + 12 + 6


def test_scoring_prefix_carries_the_brief_and_is_cached(fake_claude):
    pipeline._score_with_claude(usable(2), BRIEF, [], "", 12, lambda *_: None)
    prefix = fake_claude.calls[0][1][0]
    assert "TARGET STYLE: Toy" in prefix["text"] and "Poor match if: pbr" in prefix["text"]
    assert prefix["cache_control"] == {"type": "ephemeral"}


def test_reference_images_go_before_the_candidates(fake_claude):
    from qa_support import data_url
    pipeline._score_with_claude(usable(1), BRIEF, [data_url()], "", 12, lambda *_: None)
    content = fake_claude.calls[0][1]
    assert content[0]["text"] == "STYLE REFERENCES:" and content[1]["type"] == "image"


def test_failed_scoring_batch_is_retried(fake_claude):
    fake_claude.fail_next(1)
    stats = {}
    logs = []
    out = pipeline._score_with_claude(usable(30), BRIEF, [], "", 12, logs.append, stats)
    assert len(out) == 30 and stats["unscored"] == 0
    assert any("tried again" in l for l in logs) and any("retried" in l for l in logs)


def test_batch_failing_twice_is_counted_as_unscored(monkeypatch):
    def broken_first(prefix, batch, subject):
        if batch[0][0] == 0:
            raise RuntimeError("down")
        return answer(batch)
    monkeypatch.setattr(pipeline, "_score_batch", broken_first)
    stats = {}
    out = pipeline._score_with_claude(usable(30), BRIEF, [], "", 12, lambda *_: None, stats)
    assert len(out) == 18 and stats["unscored"] == 12


def test_candidates_claude_skipped_are_counted_as_unscored(monkeypatch):
    monkeypatch.setattr(pipeline, "_score_batch", lambda p, batch, s: answer(batch)[:-1])  # drops the last one
    stats = {}
    out = pipeline._score_with_claude(usable(5), BRIEF, [], "", 12, lambda *_: None, stats)
    assert len(out) == 4 and stats["unscored"] == 1


@pytest.mark.parametrize("raw, shown", [(15, 10), (10, 10), (0, 0), (-3, 0), (6, 6)])
def test_scores_are_clamped_to_0_10(monkeypatch, raw, shown):
    monkeypatch.setattr(pipeline, "_score_batch", lambda p, batch, s: answer(batch, score=raw))
    assert pipeline._score_with_claude(usable(1), BRIEF, [], "", 12, lambda *_: None)[0]["score"] == shown


def test_ip_risk_sorts_last_then_score_then_popularity(monkeypatch):
    def ans(prefix, batch, subject):
        table = {0: (10, True), 1: (3, False), 2: (8, False), 3: (8, False)}
        return [{"index": i, "score": table[i][0], "reason": "", "ip_risk": table[i][1], "riggable": False,
                 "rig_kind": "none"} for i, _, _ in batch]
    monkeypatch.setattr(pipeline, "_score_batch", ans)
    items = usable(4)
    items[3][1]["popularity"] = 50
    out = pipeline._score_with_claude(items, BRIEF, [], "", 12, lambda *_: None)
    assert [c["uid"] for c in out] == ["c3", "c2", "c1", "c0"]


def test_scored_result_carries_claudes_fields(fake_claude):
    items = [(0, cand("k", name="Low Poly Knight"), png_bytes()), (1, cand("f", name="Fan Art Plumber"), png_bytes())]
    out = {c["uid"]: c for c in pipeline._score_with_claude(items, BRIEF, [], "", 12, lambda *_: None)}
    assert out["k"]["score"] == 9 and out["k"]["riggable"] and out["k"]["rig_kind"] == "humanoid"
    assert out["f"]["ip_risk"] is True and "game character" in out["f"]["reason"]


def test_missing_rig_kind_defaults_to_none(monkeypatch):
    def ans(prefix, batch, subject):
        return [{"index": i, "score": 5, "reason": "", "ip_risk": False, "riggable": False} for i, _, _ in batch]
    monkeypatch.setattr(pipeline, "_score_batch", ans)
    assert pipeline._score_with_claude(usable(1), BRIEF, [], "", 12, lambda *_: None)[0]["rig_kind"] == "none"


def test_score_candidates_counts_missing_thumbnails(fake_claude, fake_http):
    cands = [cand("a", thumb="https://media.example/a.jpg", name="Knight"),
             cand("b", thumb="https://media.example/b.jpg")]
    fake_http.broken_thumbs.add("https://media.example/b.jpg")
    stats = {}
    out = pipeline.score_candidates(cands, BRIEF, [], "", log=lambda *_: None, stats=stats)
    assert [c["uid"] for c in out] == ["a"] and stats == {"no_thumbnail": 1, "unscored": 0}
