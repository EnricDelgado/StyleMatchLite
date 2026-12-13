"""Licence policy: the tool's core promise. Only CC0, CC BY and Sketchfab Free Standard may reach the results;
NonCommercial, ShareAlike, NoDerivs, paid and editorial licences never. Priority 1 in TEST_PLAN.md."""

from __future__ import annotations

import pytest

import pipeline
import sources

# ---------------------------------------------------------------- classify_license (free-text licence names)

ALLOWED = [
    ("CC0 1.0", "cc0"),
    ("CC0", "cc0"),
    ("Public Domain", "cc0"),
    ("Public Domain (CC0)", "cc0"),
    ("CC BY 4.0", "by"),
    ("CC-BY 3.0", "by"),
    ("CC-BY", "by"),
    ("cc by 4.0", "by"),
    ("Creative Commons Attribution", "by"),
    ("Creative Commons Attribution 4.0 International", "by"),
    ("CC-BY-4.0", "by"),          # regression after BUG-01: the stricter split must keep plain CC BY
    ("Standard Attribution", "by"),  # "STANDARD" contains "ND" but is not the word ND
]

FORBIDDEN = [
    "CC BY-NC 4.0", "CC BY-SA 4.0", "CC BY-ND 4.0", "CC BY-NC-SA 3.0", "CC BY-NC-ND 4.0", "cc-by-nc-4.0",
    "Attribution-NonCommercial", "Attribution-ShareAlike", "Attribution-NoDerivatives",
    "Creative Commons Attribution-NonCommercial 4.0", "CC Attribution-ShareAlike",
    "Attribution-Noncommercial-Share Alike 3.0",   # caught by "NONCOMMERCIAL" despite the split "Share Alike"
    "Standard", "Editorial", "Royalty Free", "All rights reserved", "", "   ",
]

# Real licence names written with the words split by a space or hyphen. CC's own 2.x/3.0 deeds used
# "Attribution-Share Alike" and "No Derivative Works"; uploaders write "Non-Commercial" all the time.
FORBIDDEN_SPLIT_WORDS = [
    "Attribution-Share Alike 3.0",
    "CC Attribution-Non-Commercial",
    "Attribution-No Derivatives",
    "Attribution Share-Alike",
]


@pytest.mark.parametrize("text, expected", ALLOWED)
def test_allowed_licences_are_classified(text, expected):
    got = sources.classify_license(text)
    assert got is not None and got[0] == expected
    assert got[1] == text  # the original label is kept for the card and the credit line


@pytest.mark.parametrize("text", FORBIDDEN)
def test_forbidden_licences_are_rejected(text):
    assert sources.classify_license(text) is None


@pytest.mark.bug("BUG-01")   # fixed by DEV at 10:48 (words split on any non-alphanumeric + a squashed-text check)
@pytest.mark.parametrize("text", FORBIDDEN_SPLIT_WORDS + [
    "Attribution-Noncommercial-No Derivative Works 3.0",   # CC 3.0's own wording
    "CC BY NC", "cc_by_sa", "CC BY/ND 4.0", "Attribution, Non Commercial"])
def test_forbidden_licences_with_split_words_are_rejected(text):
    assert sources.classify_license(text) is None


def test_classify_license_never_returns_a_key_outside_the_policy():
    texts = [t for t, _ in ALLOWED] + FORBIDDEN
    keys = {r[0] for r in map(sources.classify_license, texts) if r}
    assert keys <= pipeline.ALLOWED_LICENSES


# ---------------------------------------------------------------- policy constants

def test_sketchfab_licence_map_is_exactly_the_policy():
    assert set(sources.SKETCHFAB_LICENSES) == pipeline.ALLOWED_LICENSES == {"cc0", "by", "free-st"}
    # the reverse map is what filters search results: label -> key, nothing else
    assert sources.SKETCHFAB_BY_LABEL == {v: k for k, v in sources.SKETCHFAB_LICENSES.items()}


def test_polypizza_licence_param_only_asks_for_allowed_licences():
    assert set(sources.POLYPIZZA_LICENSE_PARAM) <= pipeline.ALLOWED_LICENSES


# ---------------------------------------------------------------- credit lines (CSV export, in-game credits)

def test_cc_by_credit_names_model_author_link_and_licence():
    line = sources.credit_line("Knight", "Ann", "https://x/m/1", "by", "CC Attribution")
    assert line.startswith('"Knight" by Ann (https://x/m/1)')
    assert "CC Attribution" in line and sources.CC_BY_URL in line


def test_cc_by_4_label_links_the_4_0_deed():
    assert sources.CC_BY_URL in sources.credit_line("A", "B", "u", "by", "CC-BY 4.0")


def test_cc_by_other_version_points_to_the_model_page_not_the_4_0_deed():
    line = sources.credit_line("A", "B", "u", "by", "CC-BY 3.0")
    assert sources.CC_BY_URL not in line and "see model page" in line


def test_cc0_credit_says_optional():
    line = sources.credit_line("Rock", "Bo", "https://x/m/2", "cc0", "CC0 Public Domain")
    assert "CC0" in line and "optional" in line


def test_free_standard_credit_keeps_its_label():
    assert sources.credit_line("Chest", "Cy", "u", "free-st", "Free Standard").endswith("- Free Standard")


@pytest.mark.parametrize("key, required", [("by", True), ("cc0", False), ("free-st", False)])
def test_candidate_marks_attribution_required_only_for_cc_by(key, required):
    c = sources.candidate("sketchfab", "u1", "N", "https://x", None, "A", key, "label", 10, 1)
    assert c["attribution_required"] is required


# ---------------------------------------------------------------- the pipeline only asks for allowed licences

def test_run_drops_unknown_licences_from_the_request(fake_claude, fake_http):
    out = pipeline.run({"description": "toy", "subject": "", "images": [], "sources": ["sketchfab"],
                        "licenses": ["cc0", "by-nc", "editorial"], "max_candidates": 12}, lambda *_: None)
    asked = {u.split("license=")[1].split("&")[0] for u in fake_http.urls("sketchfab.com/v3/search?")}
    assert asked == {"cc0"}
    assert all(r["license"] in pipeline.ALLOWED_LICENSES for r in out["results"])


@pytest.mark.bug("BUG-02")   # fixed by DEV at 10:48
def test_results_respect_the_licences_the_user_picked(fake_claude, fake_http):
    out = pipeline.run({"description": "toy", "subject": "", "images": [], "sources": ["sketchfab"],
                        "licenses": ["cc0"], "max_candidates": 12}, lambda *_: None)
    assert out["results"] and {r["license"] for r in out["results"]} == {"cc0"}


@pytest.mark.bug("BUG-02")
@pytest.mark.parametrize("picked, expected", [(["cc0"], {"cc0"}), (["by"], {"by"}), (["free-st"], {"free-st"}),
                                              (["cc0", "free-st"], {"cc0", "free-st"})])
def test_each_licence_choice_returns_only_that_licence(fake_claude, fake_http, monkeypatch, picked, expected):
    monkeypatch.setenv("POLYPIZZA_API_KEY", "k")
    out = pipeline.run({"description": "toy", "subject": "", "images": [], "sources": [], "pages": 2,
                        "licenses": picked, "max_candidates": 72}, lambda *_: None)
    assert out["results"] and {r["license"] for r in out["results"]} == expected
