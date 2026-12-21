"""Render the built ReUI preview with a Chromium browser and synthetic fixtures."""

import argparse
import json
import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "ui" / "dashboard" / "reui-preview" / "dist"
VIEWPORTS = {"desktop": (1366, 900), "narrow": (390, 844)}
STATES = {
    "ready": ("Snapshot ready", True),
    "incident": ("Dead-letter snapshot", True),
    "stale": ("Stale snapshot", True),
    "degraded": ("Offline snapshot", True),
    "loading": ("Loading snapshot", False),
    "empty": ("No activity yet", False),
    "error": ("Could not load snapshot", False),
    "denied": ("Permission denied", False),
}


def check_preview(browser, origin, output, name, width, height):
    context = browser.new_context(
        viewport={"width": width, "height": height}, reduced_motion="reduce", service_workers="block"
    )
    issues = []

    def allow_loopback(route):
        if not route.request.url.startswith(origin + "/"):
            issues.append("Browser attempted to access an external origin")
            route.abort()
            return
        if route.request.method != "GET" or route.request.resource_type in {
            "xhr", "fetch", "websocket", "eventsource",
        }:
            issues.append("Unexpected data or mutation request")
            route.abort()
            return
        route.continue_()

    context.route("**/*", allow_loopback)
    def reject_socket(socket):
        issues.append("Unexpected WebSocket")
        socket.close()

    context.route_web_socket("**/*", reject_socket)
    page = context.new_page()
    page.on("pageerror", lambda error: issues.append(str(error)))
    page.on("response", lambda response: issues.append(str(response.status))
            if response.status >= 400 else None)
    page.goto(origin + "/fixture-preview.html", wait_until="load")
    picker = page.get_by_role("combobox", name="View state")
    page.keyboard.press("Tab")
    expect(picker).to_be_focused()
    assert picker.evaluate("e => parseFloat(getComputedStyle(e).outlineWidth) >= 2")
    assert page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
    picker.press("ArrowDown")
    expect(page.locator("#fixture-status")).to_contain_text("Stale snapshot")

    for state, (title, visible) in STATES.items():
        picker.select_option(state)
        state_alert = page.locator("#fixture-status[data-slot=alert]")
        expect(state_alert.locator("[data-slot=alert-title]")).to_have_text(title)
        if state in {"error", "denied"}:
            expect(state_alert).to_have_attribute("role", "alert")
        else:
            expect(state_alert).to_have_attribute("role", "status")
        expect(page.locator("#project-data")).to_have_attribute(
            "aria-busy", "true" if state == "loading" else "false"
        )
        runs = page.get_by_role("region", name="Project runs").locator("tbody tr")
        project = page.locator("#project-data")
        attention = page.get_by_role("region", name="Attention")
        queue = page.get_by_role("region", name="Queue summary")
        run_detail = page.get_by_role("region", name="Run details")
        outbox = page.get_by_role("region", name="Outbox deliveries")
        audit = project.get_by_role("region", name="Project audit")
        if visible:
            unknown = queue.get_by_text("UNKNOWN dispatch outcome", exact=True)
            expect(unknown).to_have_count(1 if state == "incident" else 0)
            expect(audit.locator("tbody tr")).to_have_count(2)
            expect(audit.locator("tbody tr").first.get_by_role("cell")).to_have_text(
                ["audit_001", "run.created", "10:00:00"]
            )
            expect(audit.get_by_text("audit_outside")).to_have_count(0)
            expect(outbox.locator("tbody tr")).to_have_count(3 if state == "incident" else 2)
            expect(outbox.get_by_text("evt_042", exact=False)).to_have_count(
                1 if state == "incident" else 0
            )
            expect(outbox.locator("button, form")).to_have_count(0)
            expect(queue.locator("dd")).to_have_text(
                ["0", "1", "1"] if state == "incident" else ["1", "1", "0"]
            )
            expect(queue.get_by_test_id("dispatch-backlog")).to_have_text(
                "Dispatch jobs (local snapshot): 1 pending · "
                + ("1 retry · 1 unknown" if state == "incident" else "0 retry · 0 unknown")
            )
            inspect_run = run_detail.get_by_role("combobox", name="Inspect run")
            expect(inspect_run).to_have_value("run_024")
            expect(run_detail.locator("dd")).to_have_text([
                "att_021", "Succeeded", "2026-01-15T10:10:00Z", "Validate artifact head",
            ])
            expect(runs).to_have_count(3 if state == "incident" else 2)
            expect(runs.nth(1).get_by_role("cell")).to_have_text(["run_023", "quality-check", "Running"])
            expect(run_detail.locator("dt")).to_have_text([
                "Attempt (UI fixture)", "Run status", "Started (UTC, UI fixture)", "Related tasks (UI fixture)",
            ])
            expect(project.get_by_text("run_outside", exact=True)).to_have_count(0)
            expect(attention).to_be_visible()
            badge = runs.first.locator("[data-slot=badge]")
            expect(badge).to_have_text("Succeeded")
            badge_color = badge.evaluate("node => getComputedStyle(node).backgroundColor")
            assert badge_color not in {"transparent", "rgba(0, 0, 0, 0)"}
            if state == "incident":
                expect(runs.last.get_by_role("cell")).to_have_text(["run_022", "incident-rehearsal", "Running"])
                note = attention.get_by_role("note")
                expect(note).to_have_count(1)
                expect(note).to_contain_text("Dead-letter requires review")
                disclosure = note.locator("summary")
                expect(disclosure).to_have_text("Attempt details for run_022")
                details = note.get_by_text("Attempt: att_019 · Event: evt_042", exact=True)
                expect(details).to_be_hidden()
                picker.focus()
                page.keyboard.press("Tab")
                expect(disclosure).to_be_focused()
                page.keyboard.press("Enter")
                expect(details).to_be_visible()
                expect(note.get_by_text("The fixture retry limit", exact=False)).to_be_visible()
                page.keyboard.press("Space")
                expect(details).to_be_hidden()
                page.keyboard.press("Enter")
                expect(details).to_be_visible()
                expect(attention.locator("button, input, form")).to_have_count(0)
                disclosure.press("Tab")
                expect(inspect_run).to_be_focused()
                inspect_run.press("End")
                expect(inspect_run).to_have_value("run_022")
                expect(run_detail.locator("dd")).to_have_text([
                    "att_019", "Running", "2026-01-15T10:00:00Z", "Review recovery evidence",
                ])
            else:
                expect(attention.get_by_text("No attention events in this snapshot.")).to_be_visible()
                expect(attention.get_by_role("note")).to_have_count(0)
                expect(attention.locator("summary")).to_have_count(0)
                expect(project.get_by_text("att_019", exact=False)).to_have_count(0)
        else:
            expect(audit).to_have_count(0)
            expect(project).to_be_empty()
            expect(project.get_by_test_id("dispatch-backlog")).to_have_count(0)
            expect(runs).to_have_count(0)
            expect(queue).to_have_count(0)
            expect(run_detail).to_have_count(0)
            expect(attention).to_have_count(0)
            expect(outbox).to_have_count(0)
            expect(page.get_by_role("searchbox")).to_have_count(0)
        if state == "ready":
            # Contrast of real text and its opaque panel/control surface, not palette guesses.
            for selector, surface in [
                ("#runs-heading", ".panel"), (".queue-panel .muted", ".panel"),
                ("input[type=search]", "input"), (".queue-counts dt", ".panel"),
            ]:
                ratio = page.locator(selector).first.evaluate(r"""(el, surface) => {
                  const light = value => {
                    const rgb = value.match(/[\d.]+/g).slice(0, 3).map(Number)
                      .map(v => v / 255).map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
                    return .2126 * rgb[0] + .7152 * rgb[1] + .0722 * rgb[2];
                  };
                  const text = light(getComputedStyle(el).color);
                  const background = light(getComputedStyle(el.closest(surface)).backgroundColor);
                  return (Math.max(text, background) + .05) / (Math.min(text, background) + .05);
                }""", surface)
                assert ratio >= 4.5, (selector, ratio)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.evaluate("window.scrollTo(0, 0)")
        page.screenshot(path=output / f"{name}-{state}.png", full_page=True)

    picker.select_option("ready")
    audit = page.get_by_role("region", name="Project audit")
    action = audit.get_by_role("combobox", name="Audit action")
    ids = audit.locator("tbody tr td:first-child")
    next_page = audit.get_by_role("button", name="Next audit page")
    previous = audit.get_by_role("button", name="Previous audit page")
    expect(previous).to_be_disabled()
    next_page.press("Enter")
    expect(ids).to_have_text(["audit_003", "audit_004"])
    expect(next_page).to_be_disabled()
    action.select_option("run.created")
    expect(ids).to_have_text(["audit_001", "audit_003"])
    expect(previous).to_be_disabled()
    next_page.press("Enter")
    expect(ids).to_have_text(["audit_004"])
    expect(next_page).to_be_disabled()
    previous.press("Enter")
    expect(ids).to_have_text(["audit_001", "audit_003"])
    action.select_option("review.requested")
    expect(ids).to_have_text(["audit_002"])
    expect(previous).to_be_disabled()
    expect(next_page).to_be_disabled()
    picker.select_option("denied")
    expect(audit).to_have_count(0)
    picker.select_option("ready")
    expect(action).to_have_value("")
    expect(ids).to_have_text(["audit_001", "audit_002"])
    outbox = page.get_by_role("region", name="Outbox deliveries")
    delivery_filter = outbox.get_by_role("combobox", name="Delivery status")
    delivery_filter.press("End")
    expect(delivery_filter).to_have_value("dead_letter")
    expect(outbox.get_by_role("status")).to_have_text("No deliveries match this status.")
    expect(outbox.get_by_role("table")).to_have_count(0)

    picker.select_option("incident")
    expect(delivery_filter).to_have_value("all")
    delivery_filter.press("End")
    expect(outbox.get_by_role("status")).to_have_text("1 of 3 deliveries")
    delivery_cells = outbox.get_by_role("cell")
    expect(delivery_cells).to_have_count(3)
    expect(delivery_cells.nth(0)).to_contain_text("evt_042")
    expect(delivery_cells.nth(0)).to_contain_text("Notification")
    expect(delivery_cells.nth(1)).to_have_text("Dead-letter")
    expect(delivery_cells.nth(2)).to_have_text("3")
    page.get_by_text("Attempt details for run_022", exact=True).click()
    page.get_by_role("combobox", name="Inspect run").select_option("run_022")
    picker.select_option("denied")
    expect(page.get_by_role("combobox", name="Inspect run")).to_have_count(0)
    expect(page.locator("#project-data")).to_be_empty()
    expect(page.get_by_text("att_019", exact=False)).to_have_count(0)
    expect(page.get_by_text("evt_042", exact=False)).to_have_count(0)

    picker.select_option("ready")
    search = page.get_by_role("searchbox", name="Filter tasks")
    search.focus()
    search.press_sequentially("artifact")
    expect(page.locator("#task-list article")).to_have_count(1)
    summary = page.locator("#task-list").get_by_text("Validate artifact head", exact=True)
    page.keyboard.press("Tab")
    expect(summary).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#task-list details[open]")).to_contain_text("task_181")
    expect(page.locator("#task-list details[open]")).to_contain_text(
        "Queue stage: Complete · Run: run_024"
    )
    queue_counts = page.get_by_role("region", name="Queue summary").locator("dd")
    expect(queue_counts).to_have_text(["1", "1", "0"])
    search.fill("nonexistent")
    expect(page.locator("#task-list")).to_contain_text("No tasks match this filter.")
    search.fill("")
    page.get_by_role("navigation", name="Task pages").get_by_role("button", name="Next").click()
    expect(page.get_by_role("navigation", name="Task pages")).to_contain_text("Page 2 of 2")
    assert not issues, issues
    context.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    assert (DIST / "index.html").is_file(), "Run npm ci and npm run build first"
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    handler = partial(SimpleHTTPRequestHandler, directory=str(DIST))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server, sync_playwright() as engine:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            browser = engine.chromium.launch()
            for name, (width, height) in VIEWPORTS.items():
                check_preview(
                    browser, f"http://127.0.0.1:{server.server_port}", output, name, width, height
                )
            version = browser.version
            browser.close()
        finally:
            server.shutdown()
            thread.join()
    manifest = {
        "scope": "built ReUI fixture preview only; not staging or production evidence",
        "tested_commit": revision,
        "browser": f"Chromium {version}",
        "viewports": VIEWPORTS,
        "fixture_states": list(STATES),
        "checks": [
            "ReUI Badge/Alert", "keyboard", "filter/pagination", "loopback-only browser",
            "project-scoped runs query with distinct fixture details",
            "event-driven attention", "denied suppression", "no mutation requests",
            "scoped application-filtered audit pages", "UNKNOWN dispatch outcomes",
            "focused control outline", "panel/control text contrast", "reduced motion",
            "snapshot-derived queue counts", "keyboard run details", "task-to-run association",
            "read-only outbox and keyboard status filter", "project-scoped dispatch backlog",
        ],
    }
    print(json.dumps(manifest))
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
