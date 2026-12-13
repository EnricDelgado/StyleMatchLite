"""The page in headless Chromium against `server.py --demo` (recorded search, bundled CC0 characters, no Claude):
demo indicator, search form validation, results and filters, licence and source choice, favourites, CSV export,
the Animate dialog (Blender only) and which models it is offered for. Screenshots in evidencias/capturas_ui/.
Priority 2 (F11, F9) and the P1 rules as the user sees them (licences, fan-art flag, credits)."""

from __future__ import annotations

import csv
import io
import json

import pytest

from qa_support import ROOT

DEMO = json.loads((ROOT / "demo" / "search.json").read_text())["summary"]

ALL = DEMO["results"]
DEMO_UIDS = {"polypizza:TFlEjNafR1", "polypizza:83DpVkzvWk"}
CLIP_MENU = json.loads((ROOT / "assets/animations/clips.json").read_text())


def search(ui, description="chunky toy characters", licences=None, sources_=None):
    """Fill the form like a user and wait for the results grid."""
    p = ui.p
    p.fill("#desc", description)
    if licences is not None:
        for lic in ("cc0", "by", "free-st"):
            p.set_checked(f'.checks input[value="{lic}"]', lic in licences)
    if sources_ is not None:
        for s in ("sketchfab", "polypizza", "polyhaven"):
            p.set_checked(f'[data-src="{s}"]', s in sources_)
    with p.expect_response(lambda r: r.url.endswith("/api/jobs") and r.request.method == "POST"):
        p.click("#go")
    p.wait_for_selector("#toolbar:not([hidden])", timeout=15000)
    p.wait_for_function("() => document.getElementById('go').textContent === 'Show demo results'")


def visible_cards(ui) -> list[dict]:
    return ui.p.eval_on_selector_all("#grid .card", """cards => cards.map(c => ({
        uid: c.dataset.uid,
        name: c.querySelector('.name').textContent,
        source: c.querySelector('.by').textContent,
        lic: c.querySelector('.lic').textContent,
        score: +c.querySelector('.score').firstChild.textContent,
        fanart: !!c.querySelector('.badge.bad'),
        demo: !!c.querySelector('.badge.demo'),
        anim: c.querySelector('.anim-btn') ? (c.querySelector('.anim-btn').disabled ? 'off' : 'on') : null,
        animWhy: c.querySelector('.anim-btn') ? c.querySelector('.anim-btn').title : null}))""")


def set_min_score(ui, n):
    ui.p.eval_on_selector("#min", "(el, n) => { el.value = n; el.dispatchEvent(new Event('input')); }", n)


# ---------------------------------------------------------------- demo indicator

def test_demo_mode_is_clearly_indicated(ui, shot):
    p = ui.p
    assert p.is_visible("#demotag") and p.inner_text("#demotag") == "DEMO"
    bar = p.inner_text("#demobar")
    assert "Demo mode." in bar and "Cool Bannana Guy" in bar and "Human Dude Guy" in bar and "No Claude calls" in bar
    assert p.title() == "StyleMatch Lite (demo)" and p.inner_text("#go") == "Show demo results"
    shot(p, "inicio")
    assert ui.page_errors == []


# ---------------------------------------------------------------- form validation (before any request)

@pytest.mark.parametrize("setup, message", [
    ({"description": ""}, "Describe the art style or add at least one reference image."),
    ({"licences": []}, "Pick at least one license."),
    ({"sources_": []}, "Pick at least one source."),
])
def test_form_errors_stop_the_search(ui, shot, setup, message):
    p = ui.p
    p.fill("#desc", setup.get("description", "toy style"))
    for lic in ("cc0", "by", "free-st"):
        p.set_checked(f'.checks input[value="{lic}"]', lic in setup.get("licences", ["cc0", "by", "free-st"]))
    for s in ("sketchfab", "polypizza", "polyhaven"):
        p.set_checked(f'[data-src="{s}"]', s in setup.get("sources_", ["sketchfab", "polypizza", "polyhaven"]))
    requests = []
    p.on("request", lambda r: "/api/jobs" in r.url and requests.append(r.url))
    p.click("#go")
    assert p.inner_text("#goerr") == message and p.is_visible("#goerr")
    p.wait_for_timeout(300)
    assert requests == []
    shot(p, "error")


# ---------------------------------------------------------------- results and toolbar filters

def test_search_shows_the_recorded_results_with_default_filters(ui, shot):
    search(ui)
    p = ui.p
    expected = [r for r in ALL if r["score"] >= 5 and not r["ip_risk"]]       # Min score 5, Hide IP-risk on
    cards = visible_cards(ui)
    assert {c["uid"] for c in cards} == {r["uid"] for r in expected}
    assert p.inner_text("#count") == f"{len(expected)} of {len(ALL)} models"
    scores = [c["score"] for c in cards]
    assert scores == sorted(scores, reverse=True)                              # best match first
    assert DEMO["brief"]["style_name"] in p.inner_text("#brief")
    assert p.query_selector("#more") is None              # demo: no "Score more" (remaining = 0)
    shot(p, "resultados")
    assert ui.page_errors == []


def test_min_score_and_ip_filters(ui, shot):
    search(ui)
    p = ui.p
    set_min_score(ui, 0)
    assert len(visible_cards(ui)) == sum(not r["ip_risk"] for r in ALL)
    p.uncheck("#hideip")
    cards = visible_cards(ui)
    assert len(cards) == len(ALL) and p.inner_text("#count") == f"{len(ALL)} of {len(ALL)} models"
    fan = [c for c in cards if c["fanart"]]
    assert {c["uid"] for c in fan} == {r["uid"] for r in ALL if r["ip_risk"]} and fan
    assert all(c["score"] >= 0 for c in cards)
    shot(p, "fan_art_visible")
    set_min_score(ui, 10)
    assert visible_cards(ui) == [] and "Lower the minimum score" in p.inner_text("#empty")


@pytest.mark.parametrize("src, label", [("sketchfab", "Sketchfab"), ("polypizza", "Poly Pizza")])
def test_source_filter_in_the_toolbar(ui, shot, src, label):
    search(ui)
    set_min_score(ui, 0)
    ui.p.select_option("#srcfilter", src)
    cards = visible_cards(ui)
    assert cards and all(c["source"].endswith(label) for c in cards)
    assert len(cards) == sum(r["source"] == src and not r["ip_risk"] for r in ALL)
    shot(ui.p, "fuente")


@pytest.mark.parametrize("licences, shown", [
    (["cc0"], {"CC0 · no credit needed"}),
    (["by"], {"CC BY · credit the author"}),
    (["free-st"], {"Free Standard"}),
    (["cc0", "free-st"], {"CC0 · no credit needed", "Free Standard"}),
])
def test_licence_choice_in_the_form(ui, shot, licences, shown):
    search(ui, licences=licences)
    set_min_score(ui, 0)
    ui.p.uncheck("#hideip")
    cards = visible_cards(ui)
    assert {c["lic"] for c in cards} == shown
    assert len(cards) == sum(r["license"] in licences for r in ALL)
    shot(ui.p, "licencias")


def test_source_choice_in_the_form(ui):
    search(ui, sources_=["polypizza"])
    set_min_score(ui, 0)
    ui.p.uncheck("#hideip")
    cards = visible_cards(ui)
    assert cards and all(c["source"].endswith("Poly Pizza") for c in cards)


# ---------------------------------------------------------------- Animate: offered only for the demo characters

def test_animate_is_enabled_only_for_the_bundled_characters(ui, shot):
    search(ui)
    set_min_score(ui, 0)
    ui.p.uncheck("#hideip")
    cards = visible_cards(ui)
    on = {c["uid"] for c in cards if c["anim"] == "on"}
    off = [c for c in cards if c["anim"] == "off"]
    assert on == DEMO_UIDS
    assert {c["uid"] for c in cards if c["demo"]} == DEMO_UIDS
    assert off and all("Demo mode animates only the bundled demo characters" in c["animWhy"] for c in off)
    assert {c["uid"] for c in cards if c["anim"]} == {r["uid"] for r in ALL if r["animatable"]}
    ui.p.locator(".card", has=ui.p.locator(".anim-btn[disabled]")).first.scroll_into_view_if_needed()
    shot(ui.p, "animate_desactivado")


def test_without_blender_animate_is_off_and_says_why(page, tmp_path):
    """A machine without Blender (the CI runners, a reviewer's laptop): search still works, Animate is offered
    nowhere and says how to fix it."""
    from qa_support import QA_PORT, start_app_process, stop_app_process
    proc, base = start_app_process(tmp_path, "--demo", port=QA_PORT + 1,
                                   env={"BLENDER_BIN": str(tmp_path / "no-blender-here")})
    try:
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base) else r.abort())
        with page.expect_response(lambda r: r.url.endswith("/api/config")):
            page.goto(base + "/")
        page.wait_for_function("() => document.getElementById('go').textContent === 'Show demo results'")
        w = type("W", (), {"p": page})()
        search(w)
        set_min_score(w, 0)
        page.uncheck("#hideip")
        cards = visible_cards(w)
        assert cards and not [c for c in cards if c["anim"] == "on"]
        demo = [c for c in cards if c["uid"] in DEMO_UIDS]
        assert len(demo) == 2 and all("Blender was not found" in c["animWhy"] for c in demo)
    finally:
        stop_app_process(proc)


def test_animate_dialog_offers_only_the_blender_pipeline(ui, shot):
    search(ui)
    p = ui.p
    p.click('[data-anim="polypizza:TFlEjNafR1"]')
    p.wait_for_selector("#anim[open]")
    assert p.inner_text("#atitle") == "Animate “Cool Bannana Guy”"
    note = p.inner_text("#anote")
    assert "Demo mode" in note and "Blender" in note and "Rigify" in note and "no Claude call" in note
    boxes = p.eval_on_selector_all("[data-aclip]", "els => els.map(e => [e.dataset.aclip, e.checked])")
    assert [b[0] for b in boxes] == [c["id"] for c in CLIP_MENU["clips"]]
    assert {b[0] for b in boxes if b[1]} == set(CLIP_MENU["default"])
    # one pipeline: no engine or rigger choice, one start button
    assert p.eval_on_selector("#anim", "d => d.querySelectorAll('select, input[type=radio]').length") == 0
    assert p.eval_on_selector("#anim", "d => d.querySelectorAll('button.primary').length") == 1
    shot(p, "dialogo")
    for b in boxes:
        p.set_checked(f'[data-aclip="{b[0]}"]', False)
    p.click("#astart")
    assert p.inner_text("#aerr") == "Pick at least one animation."
    assert p.is_visible("#anim")
    p.click("#anim .bar button")
    assert not p.is_visible("#anim")


# ---------------------------------------------------------------- favourites (server-side, survive a reload)

def test_favourites_survive_a_reload_and_can_be_removed(ui, shot):
    p = ui.p
    search(ui)
    first = visible_cards(ui)[0]
    start = int(p.inner_text("#favcount"))
    with p.expect_response(lambda r: r.url.endswith("/api/favourites") and r.request.method == "POST"):
        p.click(f'[data-fav="{first["uid"]}"]')
    assert int(p.inner_text("#favcount")) == start + 1
    assert p.get_attribute(f'#grid [data-fav="{first["uid"]}"]', "aria-pressed") == "true"
    p.reload()
    p.wait_for_function(f"() => +document.getElementById('favcount').textContent === {start + 1}")
    p.click('[data-tab="favs"]')
    assert p.is_visible("#favbar") and not p.is_visible("#toolbar")
    favs = visible_cards(ui)
    assert favs[0]["uid"] == first["uid"]
    assert DEMO["brief"]["style_name"] in p.inner_text(f'.card[data-uid="{first["uid"]}"] .from')
    shot(p, "favoritos")
    with p.expect_response(lambda r: r.url.endswith("/api/favourites") and r.request.method == "POST"):
        p.click(f'#grid [data-fav="{first["uid"]}"]')
    assert int(p.inner_text("#favcount")) == start
    assert first["uid"] not in {c["uid"] for c in visible_cards(ui)}


# ---------------------------------------------------------------- CSV export with credits

def read_download(download) -> list[dict]:
    with open(download.path(), encoding="utf-8") as fh:
        text = fh.read()
    return list(csv.DictReader(io.StringIO(text)))


def test_export_selected_csv_has_the_credits(ui, shot):
    p = ui.p
    search(ui)
    set_min_score(ui, 0)
    by = next(r for r in ALL if r["license"] == "by" and not r["ip_risk"])
    cc0 = next(r for r in ALL if r["license"] == "cc0" and not r["ip_risk"])
    for r in (by, cc0):
        p.check(f'[data-sel="{r["uid"]}"]')
    assert p.inner_text("#export") == "Export selected (2)"
    shot(p, "seleccion")
    with p.expect_download() as d:
        p.click("#export")
    assert d.value.suggested_filename == "stylematch-picks.csv"
    rows = read_download(d.value)
    assert list(rows[0]) == ["name", "source", "author", "license", "credit_required", "faces", "score", "url",
                             "credit_line"]
    got = {row["name"]: row for row in rows}
    assert set(got) == {by["name"], cc0["name"]}
    assert got[by["name"]]["credit_required"] == "yes" and got[by["name"]]["credit_line"] == by["credit"]
    assert got[by["name"]]["author"] == by["author"] and got[by["name"]]["url"] == by["url"]
    assert got[cc0["name"]]["credit_required"] == "no" and got[cc0["name"]]["license"] == cc0["license_label"]


def test_export_without_picks_explains_what_to_do(ui, shot):
    search(ui)
    ui.p.click("#export")
    assert "Tick “Pick”" in ui.p.inner_text("#toasts")
    shot(ui.p, "aviso")


def test_export_favourites_csv(ui):
    p = ui.p
    search(ui)
    uid = visible_cards(ui)[0]["uid"]
    with p.expect_response(lambda r: r.url.endswith("/api/favourites") and r.request.method == "POST"):
        p.click(f'[data-fav="{uid}"]')
    p.click('[data-tab="favs"]')
    with p.expect_download() as d:
        p.click("#favexport")
    assert d.value.suggested_filename == "stylematch-favourites.csv"
    rows = read_download(d.value)
    assert uid in {r["uid"] for r in ALL if r["name"] in {row["name"] for row in rows}}
    with p.expect_response(lambda r: r.url.endswith("/api/favourites") and r.request.method == "POST"):
        p.click(f'#grid [data-fav="{uid}"]')                                      # leave the list as it was


def test_csv_quotes_commas_and_quotes(ui):
    """Names with commas and double quotes must not break the CSV columns."""
    p = ui.p
    search(ui)
    rows = p.evaluate("""() => new Promise(res => {
        const orig = URL.createObjectURL;
        URL.createObjectURL = b => { b.text().then(res); return orig(b); };
        exportCSV([{name: 'Knight, "the brave"', source_label: 'Sketchfab', author: 'A', license_label: 'CC Attribution',
                    attribution_required: true, faces: null, score: 9, url: 'u', credit: 'x "y", z'}], 't.csv');
    })""")
    row = list(csv.reader(io.StringIO(rows)))[1]
    assert row[0] == 'Knight, "the brave"' and row[5] == "" and row[8] == 'x "y", z'


def export_rows(ui, model: dict) -> list[str]:
    """Run the page's exportCSV on one model and return the data row as a spreadsheet would split it."""
    text = ui.p.evaluate("""m => new Promise(res => {
        const orig = URL.createObjectURL;
        URL.createObjectURL = b => { b.text().then(res); return orig(b); };
        exportCSV([m], 't.csv');
    })""", model)
    return list(csv.reader(io.StringIO(text, newline="")))[1]


BASE = {"name": "Knight", "source_label": "S", "author": "A", "license_label": "CC0", "attribution_required": False,
        "faces": 1, "score": 1, "url": "u", "credit": "c"}


# BUG-06 (closed by DEV at 11:25, verified by QA): cells starting with = + - @ ran as formulas in a spreadsheet.
@pytest.mark.bug("BUG-06")
@pytest.mark.parametrize("field, value", [
    ("name", '=HYPERLINK("http://evil.example","click")'),
    ("author", "@me"),
    ("credit", "+cmd|' /C calc'!A0"),
    ("name", "-2+3"),
    # widened by DEV's fix (OWASP): a leading tab or carriage return also starts a formula in some programs
    ("name", "\t=1+1"),
    ("author", "\r=1+1"),
])
def test_csv_neutralises_formula_cells(ui, field, value):
    search(ui)
    row = export_rows(ui, {**BASE, field: value})
    cell = row[["name", "source_label", "author"].index(field)] if field != "credit" else row[8]
    assert cell == "'" + value                                  # a leading ' and the text otherwise intact
    assert not any(c[:1] in ("=", "+", "-", "@", "\t", "\r") for c in row)


@pytest.mark.bug("BUG-06")
def test_csv_leaves_ordinary_cells_alone(ui):
    """The fix must not touch normal names, a formula sign in the middle, or empty cells."""
    search(ui)
    row = export_rows(ui, {**BASE, "name": "Low-poly Knight = hero", "author": "me@site", "faces": None})
    assert row[0] == "Low-poly Knight = hero" and row[2] == "me@site" and row[5] == ""


# ---------------------------------------------------------------- the page stays local and clean

def test_the_page_makes_no_calls_except_thumbnails_and_the_3d_library(ui):
    search(ui)
    set_min_score(ui, 0)
    ui.p.uncheck("#hideip")
    ui.p.wait_for_timeout(500)
    hosts = {u.split("/")[2] for u in ui.external}
    # third-party thumbnails (stubbed here) and the three.js CDN (blocked here): nothing else, no API, no Claude
    assert hosts <= {"media.sketchfab.com", "static.poly.pizza", "cdn.jsdelivr.net"}, hosts
    assert ui.page_errors == []
    real = [e for e in ui.console_errors if "ERR_FAILED" not in e and "Failed to load resource" not in e
            and "three" not in e]
    assert real == []


# ---------------------------------------------------------------- full Animate in the page (needs Blender)

@pytest.mark.blender
@pytest.mark.allow_hosts("cdn.jsdelivr.net")      # three.js for the 3D viewer: a library, not an API
def test_animate_a_demo_character_and_play_it_in_the_viewer(ui, shot):
    p = ui.p
    try:
        p.wait_for_function("() => typeof window.showAnimated === 'function'", timeout=15000)
    except Exception:
        pytest.skip("three.js (cdn.jsdelivr.net) could not be loaded: no 3D viewer offline")
    search(ui)
    set_min_score(ui, 0)
    p.click('[data-anim="polypizza:83DpVkzvWk"]')
    for box in p.query_selector_all("[data-aclip]"):
        box.set_checked(box.get_attribute("data-aclip") in ("idle", "wave"))
    p.click("#astart")
    assert p.is_visible("#drawer")
    p.wait_for_function("() => document.querySelectorAll('#clips button').length === 2", timeout=180000)
    assert [b.inner_text() for b in p.query_selector_all("#clips button")] == ["Idle", "Wave"]
    log = p.inner_text("#dlog")
    assert "Demo mode" in log and "no Claude" in log and "Done: 2 animations" in log
    assert p.is_visible("#fixrig") and p.is_visible("#editclips") and p.is_visible("#dl")
    p.click("#clips button >> text=Wave")
    p.wait_for_timeout(800)
    shot(p, "visor")
    assert ui.page_errors == []
