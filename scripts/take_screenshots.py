"""Take the README screenshots (docs/img) from a running demo-mode server, with Playwright's Chromium.

    ./run.sh --demo                       # in another terminal (or PORT=8770 ./run.sh --demo)
    .venv/bin/python -m pip install -r requirements-dev.txt   # Playwright (once)
    .venv/bin/python scripts/take_screenshots.py --server http://localhost:8765

Search -> results, the Animate dialog, the viewer playing Wave, the joint-marker editor (Fix rig) and the
finger editor (Fix fingers), all on the bundled demo character "Cool Bannana Guy". Light theme, 1440x900.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parent.parent / "docs" / "img"
CHARACTER = "polypizza:TFlEjNafR1"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--server", default="http://localhost:8765")
    a = p.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="light")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(a.server)
        page.wait_for_selector("#demobar:not([hidden])")
        page.fill("#desc", "chunky low-poly cartoon characters, flat colours, big heads")
        page.fill("#subject", "cartoon characters")
        page.click("#go")
        page.wait_for_selector(".card")
        page.wait_for_timeout(2500)   # thumbnails
        page.screenshot(path=OUT / "search-results.png")

        page.click(f'[data-anim="{CHARACTER}"]')
        page.wait_for_selector("#anim[open]")
        page.check('[data-aclip="wave"]')
        page.locator("#anim").screenshot(path=OUT / "animate-dialog.png")

        page.click("#astart")
        page.wait_for_selector("#vctl:not([hidden])", timeout=300_000)
        page.click("#clips button:text-is('Wave')")
        page.wait_for_timeout(1800)
        page.screenshot(path=OUT / "viewer.png")

        page.click("#fixrig")
        page.wait_for_selector("#rigedit:not([hidden]) .mk")
        page.wait_for_timeout(500)
        page.locator("#drawer").screenshot(path=OUT / "rig-editor.png")
        page.click("#rigcancel")

        page.click("#fixfingers")
        page.wait_for_selector("#fingeredit:not([hidden]) circle")
        page.wait_for_timeout(500)
        page.locator("#drawer").screenshot(path=OUT / "finger-editor.png")
        browser.close()
    if errors:
        raise SystemExit("page errors: " + "; ".join(errors))
    print("saved:", ", ".join(sorted(f.name for f in OUT.glob("*.png"))))


if __name__ == "__main__":
    main()
