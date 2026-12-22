"""Keyboard-only 320 CSS-pixel smoke and a four-shot fixture evidence index."""

import json
from pathlib import Path

from playwright.sync_api import expect

KEYBOARD_VIEWPORT = (320, 800)
PREVIEW_URL = "http://127.0.0.1:8765/"
PREVIEW_GUIDE = "https://github.com/yuyun-codeup/mandor-staging/blob/main/docs/owner-preview.md"
CI_WORKFLOW = "https://github.com/yuyun-codeup/mandor-staging/actions/workflows/dashboard-reui-qa.yml"
SHOTS = (
    ("01-ready-overview.png", "Ready overview", "Overview", "ready", "project_admin"),
    ("02-recovery-detail.png", "Recovery detail / stale lease", "Task and run detail", "incident", "project_admin"),
    ("03-review-brake.png", "Review / emergency brake", "Review and publish", "incident", "project_admin"),
    ("04-denied-audit.png", "Audit denied for Worker", "Audit, outbox and dead letters", "incident", "worker"),
)


def fixture_context(browser, origin, viewport):
    """Apply the same no-network/no-mutation rules to both browser paths."""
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
    return context, errors


def _focus_visible(target):
    expect(target).to_be_focused()
    evidence = target.evaluate("""element => {
      const style = getComputedStyle(element);
      const rect = element.getBoundingClientRect();
      const outline = parseFloat(style.outlineWidth);
      const margin = outline + Math.max(0, parseFloat(style.outlineOffset));
      const hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
      return {
        focusVisible: element.matches(':focus-visible'),
        painted: outline >= 2 && !['none', 'hidden'].includes(style.outlineStyle)
          && !['transparent', 'rgba(0, 0, 0, 0)'].includes(style.outlineColor) && Number(style.opacity) > 0,
        withinViewport: rect.width > 0 && rect.height > 0
          && rect.left >= margin - 1 && rect.right <= document.documentElement.clientWidth - margin + 1
          && rect.top >= -1 && rect.bottom <= innerHeight + 1,
        unobscured: hit !== null && element.contains(hit)
      };
    }""")
    assert all(evidence.values()), evidence


def _tab(page, target, *, reverse=False):
    page.keyboard.press("Shift+Tab" if reverse else "Tab")
    _focus_visible(target)


def _activate(page, button, title):
    _focus_visible(button)
    page.keyboard.press("Enter")
    expect(button).to_have_attribute("aria-current", "page")
    expect(page.get_by_role("region", name=title, exact=True)).to_be_visible()
    _focus_visible(button)


def _reflow(page, stage):
    result = page.evaluate("""() => {
      const viewport = document.documentElement.clientWidth;
      const offenders = [...document.querySelectorAll(
        '.operator-nav, .operator-controls, .operator-panel, .operator-table, .queue-counts, .run-facts'
      )].filter(element => {
        const rect = element.getBoundingClientRect();
        return rect.left < -1 || rect.right > viewport + 1 || element.scrollWidth > element.clientWidth + 1;
      }).map(element => element.className);
      return {cssWidth: innerWidth, contentWidth: viewport, rootScroll: document.documentElement.scrollWidth, offenders};
    }""")
    assert result["cssWidth"] == KEYBOARD_VIEWPORT[0], (stage, result)
    assert result["rootScroll"] <= result["contentWidth"] + 1 and not result["offenders"], (stage, result)


def _safe_dom(page):
    body = page.locator("body")
    for marker in ("restricted-dashboard-fixture-marker", "artifact_restricted", "task_outside", "audit_other"):
        expect(body).not_to_contain_text(marker)


def _capture(page, output, index):
    filename, label, view, state, role = SHOTS[index]
    expect(page.get_by_role("combobox", name="View state")).to_have_value(state)
    expect(page.get_by_role("combobox", name="Fixture role")).to_have_value(role)
    nav = page.get_by_role("navigation", name="Operator views")
    expect(nav.get_by_role("button", name=view, exact=True)).to_have_attribute("aria-current", "page")
    expect(page.get_by_role("region", name=view, exact=True)).to_be_visible()
    _reflow(page, label)
    _safe_dom(page)
    page.screenshot(path=output / filename, full_page=True)


def _audit_denied(page):
    expect(page.get_by_role("status").get_by_text("Audit access denied", exact=True)).to_be_visible()
    expect(page.get_by_role("table", name="Audit records")).to_have_count(0)
    expect(page.get_by_role("searchbox", name="Filter audit by action or correlation")).to_have_count(0)
    expect(page.get_by_role("combobox", name="Sort audit")).to_have_count(0)
    expect(page.get_by_role("navigation", name="Operator audit pages")).to_have_count(0)
    expect(page.get_by_role("table", name="Outbox records")).to_be_visible()
    expect(page.locator("#operator-records")).not_to_contain_text("corr_recovery")
    assert "corr_recovery" not in page.locator("#operator-records").aria_snapshot()


def _readiness_and_recovery(page, output, controls):
    picker, role, overview, detail, review, audit = controls
    _tab(page, picker)
    _tab(page, role)
    _tab(page, picker, reverse=True)
    _tab(page, role)
    _tab(page, overview)
    _activate(page, overview, "Overview")
    expect(picker).to_have_value("ready")
    expect(page.get_by_role("region", name="Project health")).to_be_visible()
    _capture(page, output, 0)

    _tab(page, role, reverse=True)
    _tab(page, picker, reverse=True)
    page.keyboard.press("End")
    expect(picker).to_have_value("incident")
    _tab(page, role)
    _tab(page, overview)
    _tab(page, detail)
    _activate(page, detail, "Task and run detail")
    _tab(page, review)
    _tab(page, audit)
    run = page.get_by_role("combobox", name="Inspect run")
    _tab(page, run)
    page.keyboard.press("End")
    expect(run).to_have_value("run_recovery")
    _focus_visible(run)
    expect(page.get_by_text("Stale lease", exact=True)).to_be_visible()
    expect(page.get_by_text("Fence 7", exact=False)).to_be_visible()
    expect(page.get_by_text("dispatching → unknown")).to_be_visible()
    expect(page.get_by_role("button", name="Reconcile attempt")).to_be_disabled()
    _capture(page, output, 1)

    _tab(page, audit, reverse=True)
    _tab(page, review, reverse=True)
    _activate(page, review, "Review and publish")
    expect(page.get_by_text("Emergency brake", exact=False)).to_be_visible()
    expect(page.get_by_text("engaged", exact=True)).to_be_visible()
    expect(page.get_by_text("Target drift detected")).to_be_visible()
    expect(page.get_by_text("Required · restricted")).to_be_visible()
    for disabled in ("Approve publish", "Publish changes"):
        expect(page.get_by_role("button", name=disabled)).to_be_disabled()
    _capture(page, output, 2)


def _audit_roles(page, output, controls):
    picker, role, overview, detail, review, audit = controls
    _tab(page, audit)
    _activate(page, audit, "Audit, outbox and dead letters")
    table = page.get_by_role("table", name="Audit records")
    expect(table).to_be_visible()
    search = page.get_by_role("searchbox", name="Filter audit by action or correlation")
    _tab(page, search)
    page.keyboard.type("corr_recovery")
    expect(table.locator("tbody")).to_contain_text("corr_recovery")
    _tab(page, page.get_by_role("combobox", name="Sort audit"))
    _reflow(page, "populated admin audit")

    for target in (search, audit, review, detail, overview, role):
        _tab(page, target, reverse=True)
    page.keyboard.press("End")
    expect(role).to_have_value("worker")
    _focus_visible(role)
    _audit_denied(page)
    for target in (overview, detail, review, audit):
        _tab(page, target)
    _activate(page, audit, "Audit, outbox and dead letters")
    _audit_denied(page)
    _capture(page, output, 3)

    for target in (review, detail, overview, role, picker):
        _tab(page, target, reverse=True)
    page.keyboard.press("ArrowUp")
    expect(picker).to_have_value("denied")
    expect(page.get_by_role("alert").get_by_text("Permission denied", exact=True)).to_be_visible()
    expect(page.locator("#operator-records")).to_have_count(0)
    _safe_dom(page)
    _reflow(page, "globally denied")


def check_keyboard_320(browser, origin, output):
    """Traverse from a fresh page using keyboard events only, never target.focus/locator.press."""
    output.mkdir(exist_ok=True)
    context, errors = fixture_context(browser, origin, KEYBOARD_VIEWPORT)
    try:
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        response = page.goto(origin + "/", wait_until="load")
        assert response is not None and response.ok
        expect(page.get_by_role("heading", name="Operator dashboard")).to_be_visible()
        nav = page.get_by_role("navigation", name="Operator views")
        titles = ("Overview", "Task and run detail", "Review and publish", "Audit, outbox and dead letters")
        controls = (
            page.get_by_role("combobox", name="View state"),
            page.get_by_role("combobox", name="Fixture role"),
            *(nav.get_by_role("button", name=title, exact=True) for title in titles),
        )
        assert page.evaluate("innerWidth") == KEYBOARD_VIEWPORT[0]
        _readiness_and_recovery(page, output, controls)
        _audit_roles(page, output, controls)
        assert not errors, errors
    finally:
        context.close()


def write_keyboard_index(output: Path, sha: str, browser: str) -> None:
    width, height = KEYBOARD_VIEWPORT
    index = {
        "scope": "fixture keyboard evidence only; not staging, physical-device QA, or accessibility certification",
        "tested_commit": sha,
        "browser": browser,
        "viewport_css_px": {"width": width, "height": height},
        "matrix_manifest": "../manifest.json",
        "preview_url_after_local_launcher": PREVIEW_URL,
        "preview_guide": PREVIEW_GUIDE,
        "ci_artifact_workflow": CI_WORKFLOW,
        "screenshots": [
            {"file": f, "label": label, "view": view, "state": state, "role_fixture": role}
            for f, label, view, state, role in SHOTS
        ],
    }
    assert all((output / shot[0]).is_file() for shot in SHOTS)
    (output / "index.json").write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Mandor: 320 CSS px keyboard fixture",
        "",
        f"Checkout: `{sha}` · Browser: {browser} · Viewport: {width}×{height} CSS px",
        "",
        f"Open [the loopback preview]({PREVIEW_URL}) after starting the launcher in the [owner guide]({PREVIEW_GUIDE}).",
        "See the [main 96-shot manifest](../manifest.json) and the [machine-readable index](index.json).",
        f"Find the matching CI artifact in a run of [ReUI component preview QA]({CI_WORKFLOW}).",
        "",
        "| Screenshot | View | Fixture state | Fixture role |",
        "| --- | --- | --- | --- |",
        *(f"| [{label}]({file}) | {view} | {state} | {role} |" for file, label, view, state, role in SHOTS),
        "",
        "Synthetic evidence only. No production, provider, physical-device, or certification claim.",
        "",
    ]
    (output / "index.md").write_text("\n".join(lines), encoding="utf-8")
