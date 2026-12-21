"""Browser evidence for the operator entry point, with no network or mutation."""

import argparse
import json
import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright

from check_reui_preview import DIST, ROOT, STATES

VIEWS = {
    "overview": "Overview",
    "detail": "Task and run detail",
    "review": "Review and publish",
    "events": "Audit, outbox and dead letters",
}
VIEWPORTS = {"desktop": (1366, 900), "tablet": (820, 1180), "mobile": (390, 844)}


def check(browser, origin, output, name, viewport):
    context = browser.new_context(
        viewport={"width": viewport[0], "height": viewport[1]},
        reduced_motion="reduce", service_workers="block",
    )
    errors = []

    def block_requests(route):
        request = route.request
        if (not request.url.startswith(origin + "/") or request.method != "GET"
                or request.resource_type not in {"document", "script", "stylesheet", "image", "font"}):
            errors.append("Request attempted data access, external origin, or mutation")
            route.abort()
        else:
            route.continue_()

    def reject_socket(socket):
        errors.append("Unexpected WebSocket")
        socket.close()

    context.route("**/*", block_requests)
    context.route_web_socket("**/*", reject_socket)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(origin + "/", wait_until="load")
    expect(page.get_by_role("heading", name="Operator dashboard")).to_be_visible()
    picker = page.get_by_role("combobox", name="View state")
    page.keyboard.press("Tab")
    expect(picker).to_be_focused()
    assert picker.evaluate("e => parseFloat(getComputedStyle(e).outlineWidth) >= 2")
    assert page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
    nav = page.get_by_role("navigation", name="Operator views")
    for slug, title in VIEWS.items():
        button = nav.get_by_role("button", name=title, exact=True)
        button.focus()
        button.press("Enter")
        expect(button).to_have_attribute("aria-current", "page")
        expect(page.get_by_role("region", name=title, exact=True)).to_be_visible()
        records = page.locator("#operator-records")
        for state, (heading, _) in STATES.items():
            picker.select_option(state)
            region = page.get_by_role("region", name=title, exact=True)
            expect(region).to_have_attribute("aria-busy", "true" if state == "loading" else "false")
            banner = region.locator(":scope > [data-slot=alert]")
            expect(banner).to_contain_text(heading)
            expect(banner).to_have_attribute("role", "alert" if state in {"denied", "error"} else "status")
            if state in {"loading", "denied", "error"}:
                expect(records).to_have_count(0)
            else:
                expect(records).to_be_visible()
                expect(records).not_to_contain_text("restricted-dashboard-fixture-marker")
                expect(records).not_to_contain_text("task_outside")
            if state == "incident":
                check_incident(page, records, slug)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.evaluate("window.scrollTo(0, 0)")
            page.screenshot(path=output / f"{name}-{slug}-{state}.png", full_page=True)
        picker.select_option("incident")
        if slug == "events":
            role = page.get_by_role("combobox", name="Fixture role")
            role.press("End")
            expect(page.get_by_text("Audit access denied")).to_be_visible()
            expect(page.get_by_role("table", name="Audit records")).to_have_count(0)
            expect(page.get_by_role("table", name="Outbox records")).to_be_visible()
            role.press("Home")
        check_contrast(records)
    assert not errors, errors
    context.close()


def check_incident(page, records, slug):
    if slug == "overview":
        expect(records.get_by_text("UNKNOWN dispatch outcome")).to_be_visible()
        expect(records.get_by_text("410", exact=False)).to_be_visible()
        expect(records.get_by_role("meter")).to_have_count(3)
    elif slug == "detail":
        run = records.get_by_role("combobox", name="Inspect run")
        run.press("End")
        expect(run).to_have_value("run_recovery")
        expect(records.get_by_text("Stale lease", exact=True)).to_be_visible()
        expect(records.get_by_text("Fence 7", exact=False)).to_be_visible()
        expect(records.get_by_text("Correlation: corr_recovery · Causation: cause_dispatch")).to_be_visible()
        expect(records.get_by_text("dispatching → unknown")).to_be_visible()
        expect(records.get_by_role("button", name="Reconcile attempt")).to_be_disabled()
    elif slug == "review":
        for label in ("Target drift detected", "Emergency brake", "Required · restricted", "Reviewed head"):
            expect(records.get_by_text(label, exact=False)).to_be_visible()
        expect(records.get_by_text("engaged", exact=True)).to_be_visible()
        expect(records.get_by_role("button", name="Approve publish")).to_be_disabled()
        expect(records.get_by_role("button", name="Publish changes")).to_be_disabled()
    else:
        expect(records.get_by_text("Dead letters require review")).to_be_visible()
        expect(records.get_by_role("table", name="Outbox records").get_by_text("3", exact=True)).to_be_visible()
        expect(records.get_by_role("button", name="Replay event")).to_be_disabled()
        expect(records.get_by_role("button", name="Reconcile dead letter")).to_be_disabled()
        pager = records.get_by_role("navigation", name="Operator audit pages")
        pager.get_by_role("button", name="Next").press("Enter")
        expect(pager).to_contain_text("Page 2 of 3")
        search = records.get_by_role("searchbox", name="Filter audit by action or correlation")
        search.fill("corr_recovery")
        sort = records.get_by_role("combobox", name="Sort audit")
        page.keyboard.press("Tab")
        expect(sort).to_be_focused()
        sort.press("End")
        actions = records.get_by_role("table", name="Audit records").locator("tbody tr td:first-child")
        expect(actions).to_have_text(["attempt.scheduled", "attempt.transition"])
        sort.press("Home")
        expect(actions).to_have_text(["attempt.transition", "attempt.scheduled"])
        search.fill("no matching records")
        expect(records.get_by_role("table", name="Audit records")).to_have_count(0)
        search.fill("")


def check_contrast(records):
    panel = records.locator(".operator-panel").first
    ratio = panel.evaluate(r"""panel => {
      const light = value => {
        const rgb = value.match(/[\d.]+/g).slice(0, 3).map(Number)
          .map(v => v / 255).map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
        return .2126 * rgb[0] + .7152 * rgb[1] + .0722 * rgb[2];
      };
      const fg = light(getComputedStyle(panel.querySelector('h3')).color);
      const bg = light(getComputedStyle(panel).backgroundColor);
      return (Math.max(fg, bg) + .05) / (Math.min(fg, bg) + .05);
    }""")
    assert ratio >= 4.5, ratio


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    output = parser.parse_args().output
    output.mkdir(exist_ok=True, parents=True)
    handler = partial(SimpleHTTPRequestHandler, directory=str(DIST))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server, sync_playwright() as runtime:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            browser = runtime.chromium.launch()
            for name, size in VIEWPORTS.items():
                check(browser, f"http://127.0.0.1:{server.server_port}", output, name, size)
            version = browser.version
            browser.close()
        finally:
            server.shutdown()
            thread.join()
    manifest = {
        "scope": "operator dashboard round-trip with canonical synthetic reads; not a production sign-off",
        "entry_point": "index.html",
        "tested_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "browser": f"Chromium {version}",
        "viewports": VIEWPORTS,
        "states": list(STATES),
        "views": VIEWS,
        "known_deviations": [
            "Chromium responsive viewports, not physical devices or assistive-technology certification",
            "Empty, stale, offline, loading and denied are simulated UX conditions",
            "Controls that require authority stay disabled; artifact data is withheld",
        ],
    }
    print(json.dumps(manifest))
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
