"""Exercise the documented preview through Chromium, using only local fixtures."""

import argparse
import json
import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VIEWPORTS = {"desktop": (1366, 900), "narrow": (390, 844)}
MESSAGES = {
    "ready": "Showing the local project snapshot.",
    "stale": "Stale snapshot:",
    "degraded": "Offline:",
    "loading": "Loading the project snapshot",
    "empty": "No runs or tasks yet",
    "error": "Could not load",
    "denied": "Permission denied",
}


def check_preview(browser, label, width, height, origin, output):
    context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
    errors = []
    outside = []
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))

    def allow_local(route):
        if not route.request.url.startswith(origin + "/"):
            outside.append(route.request.url.partition(":")[0])
            return route.abort()
        return route.continue_()

    page.route("**/*", allow_local)
    page.goto(origin, wait_until="load")
    picker = page.get_by_label("View state")
    # Confirm ordinary keyboard navigation reaches the fixture selector.
    for _ in range(12):
        page.keyboard.press("Tab")
        if picker.evaluate("node => node === document.activeElement"):
            break
    expect(picker).to_be_focused()
    picker.press("ArrowDown")
    expect(page.get_by_role("status")).to_contain_text(MESSAGES["stale"])

    for state, message in MESSAGES.items():
        picker.select_option(state)
        expect(page.get_by_role("status")).to_contain_text(message)
        rows = page.locator("#runs-table tr")
        if state in {"ready", "stale", "degraded"}:
            expect(rows).to_have_count(3)
            expect(rows.last).to_contain_text("UNKNOWN")
            if width <= 460:
                table = page.locator(".reui-table-wrap")
                assert table.evaluate("node => node.scrollWidth <= node.clientWidth")
            expect(page.locator("#audit")).to_contain_text("Dead-letter requires review")
            if state != "ready":
                expect(page.locator(".reui-hero-health")).to_have_count(0)
        else:
            expect(rows).to_have_count(0)
            expect(page.locator("#read-model")).to_be_empty()
            expect(page.get_by_role("searchbox")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.evaluate("window.scrollTo(0, 0)")
        page.screenshot(path=output / f"{label}-{state}.png", full_page=True)

    picker.select_option("ready")
    field = page.get_by_role("searchbox", name="Filter tasks")
    field.focus()
    field.press_sequentially("artifact")
    expect(page.locator("#task-list article")).to_have_count(1)
    summary = page.locator("#task-list summary")
    expect(summary).to_have_text("Validate artifact head")
    field.press("Tab")
    expect(summary).to_be_focused()
    summary.press("Enter")
    expect(page.locator("#task-list details[open]")).to_contain_text("task_181")
    field.fill("no such task")
    expect(page.locator("#task-list")).to_have_text("No tasks match this filter.")
    field.fill("")
    page.get_by_role("button", name="Next").click()
    expect(page.locator("#page-info")).to_have_text("Page 2 of 2")
    expect(page.locator("#task-list article")).to_have_count(1)
    assert not errors, errors
    assert not outside, outside
    context.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT / "ui" / "dashboard"))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server, sync_playwright() as engine:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            browser = engine.chromium.launch()
            for label, (width, height) in VIEWPORTS.items():
                check_preview(browser, label, width, height, f"http://127.0.0.1:{server.server_port}", output)
            browser_version = browser.version
            browser.close()
        finally:
            server.shutdown()
            thread.join()
    evidence = {
        "scope": "synthetic local browser fixtures only; not staging or production evidence",
        "tested_commit": revision,
        "browser": f"Chromium {browser_version}",
        "viewports": VIEWPORTS,
        "fixture_states": list(MESSAGES),
        "checks": ["keyboard selection and task details", "filter and pagination", "no external page requests", "no page errors", "no document overflow"],
    }
    print(json.dumps(evidence))
    (output / "manifest.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
