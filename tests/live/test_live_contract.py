"""Contract checks against the REAL services: are the fields the adapters and the scoring rely on still there?
Skipped unless --live. They spend real requests (and, for Claude, credits): run them by hand, once, when an
API may have changed:  .venv/bin/python -m pytest --live -m live
The recorded payloads in tests/data are what the default suite uses; these tests say whether they're still true."""

from __future__ import annotations

import os
import shutil

import pytest

import pipeline
import sources

pytestmark = pytest.mark.live


def test_sketchfab_search_contract():
    out = sources.search_sketchfab("low poly tree", ["cc0"], None, pages=1)
    assert out, "Sketchfab returned nothing for a very common query"
    for c in out:
        assert c["license"] == "cc0" and c["uid"].startswith("sketchfab:") and c["url"].startswith("https://sketchfab.com/")
        assert c["thumb_small"] and c["author"]


def test_polyhaven_search_contract():
    out = sources.search_polyhaven("chair", ["cc0"], None, pages=1)
    assert out and all(c["license"] == "cc0" and c["thumb"] for c in out)


@pytest.mark.skipif(not os.environ.get("POLYPIZZA_API_KEY"), reason="needs POLYPIZZA_API_KEY")
def test_polypizza_search_contract():
    out = sources.search_polypizza("tree", ["cc0", "by"], None, pages=1)
    assert out and {c["license"] for c in out} <= {"cc0", "by"}


@pytest.mark.skipif(not (os.environ.get("ANTHROPIC_API_KEY") or shutil.which("claude")),
                    reason="needs ANTHROPIC_API_KEY or the claude CLI")
def test_claude_brief_contract():
    """One real Claude call: the brief must follow the schema the pipeline reads."""
    brief = pipeline.analyze_style("chunky low poly, flat colours", "trees", [], ["sketchfab", "polyhaven"])
    assert set(brief) >= {"style_name", "style_summary", "traits", "avoid", "queries", "sources", "is_character"}
    assert 8 <= len(brief["queries"]) <= 12 and set(brief["sources"]) <= {"sketchfab", "polyhaven"}
    assert brief["is_character"] is False
