"""Exercise the actual shipped local launcher with a deliberately disposable SQLite source."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from dashboard_operator_fixture import PROJECT, RESTRICTED_MARKER, seed
from playwright.sync_api import expect, sync_playwright

from mandor.storage.sqlite import SQLiteStore

ROOT = Path(__file__).resolve().parents[1]
VIEWS = (
    "Tasks",
    "Runs",
    "Steps",
    "Attempts",
    "Recovery",
    "Approval gates",
    "Reviews",
    "Publish status",
    "Audit trail",
    "Outbox",
    "Dead letters",
    "Workflow pins",
    "Configuration",
)


@contextmanager
def launcher(database, role):
    with subprocess.Popen(
        [
            sys.executable,
            "-m",
            "mandor.dashboard",
            "--database",
            str(database),
            "--project",
            PROJECT,
            "--role",
            role,
            "--assets",
            str(ROOT / "ui/dashboard/reui-preview/dist-local"),
        ],
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            line = process.stdout.readline().strip()
            if "http://127.0.0.1:" not in line or "#session=" not in line:
                raise RuntimeError("Local launcher did not produce its private loopback session")
            url = line.split()[-1]
            yield url, "http://" + urlsplit(url).netloc
        finally:
            process.terminate()
            process.wait(timeout=5)


def run_case(browser, db, width, height, role, name, output, shots, checks):
    with launcher(db, role) as (url, origin):
        ctx = browser.new_context(
            viewport={"width": width, "height": height},
            reduced_motion="reduce",
            service_workers="block",
        )
        errors = []
        held = []
        hold_first = width == 1366

        def guard(route):
            nonlocal hold_first
            req = route.request
            u = urlsplit(req.url)
            if (
                "http://" + u.netloc != origin
                or u.scheme != "http"
                or req.method != "GET"
                or req.resource_type not in ("document", "script", "stylesheet", "fetch", "image")
            ):
                errors.append("Unexpected origin, method or resource")
                route.abort()
            elif hold_first and u.path == "/api/v1/overview":
                hold_first = False
                held.append(route)
            else:
                route.continue_()

        ctx.route("**/*", guard)
        page = ctx.new_page()
        page.on("pageerror", lambda _: errors.append("Browser script error"))
        if width == 1366:
            with page.expect_request(lambda req: req.url == origin + "/api/v1/overview"):
                page.goto(url, wait_until="domcontentloaded")
            expect(page.get_by_text("Reading local records", exact=True)).to_be_visible()
            assert len(held) == 1
            held.pop().continue_()
            checks.append("real query loading state")
        else:
            page.goto(url)
        expect(page.get_by_role("heading", name="Local SQLite")).to_be_visible()
        assert "#" not in page.url
        nav = page.get_by_role("navigation", name="Workspace navigation")

        def go(label):
            if width < 621:
                page.get_by_label("Workspace view").select_option(label=label)
            else:
                nav.get_by_role("button", name=label, exact=True).click()
            expect(page.get_by_role("heading", level=1, name=label)).to_be_visible()

        def ensure_safe():
            for marker in (
                PROJECT,
                "preview-other",
                RESTRICTED_MARKER,
                "secret_audit",
                "task_release",
                "private-record-",
                "never render this private title",
            ):
                assert marker not in page.locator("body").inner_text()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            assert not errors, errors

        def shot():
            ensure_safe()
            path = output / f"{name}.png"
            page.screenshot(path=str(path), animations="disabled")
            shots.append(
                {
                    "file": path.name,
                    "viewport": [width, height],
                    "role": role,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
            )

        if width == 1366:
            shot()
            for label in VIEWS:
                go(label)
                expect(page.get_by_role("heading", name="Project records")).to_be_visible()
                rows = page.get_by_role("list", name=label + " records")
                if label == "Configuration":
                    expect(page.get_by_text("No records to show")).to_be_visible()
                else:
                    rows.get_by_role("button").first.click()
                    expect(page.get_by_text("RECORD DETAIL", exact=True)).to_be_visible()
                    ensure_safe()
            go("Tasks")
            expect(page.get_by_role("button", name="Next")).to_be_enabled()
            page.get_by_role("button", name="Next").click()
            expect(page.get_by_text("Page 2", exact=True)).to_be_visible()
            page.get_by_label("Filter by status").select_option("failed")
            expect(page.get_by_text("No matching records")).to_be_visible()
            go("Access & capabilities")
            expect(page.get_by_text("Not connected.", exact=False)).to_be_visible()
            # Deliberately remove the CLOSED disposable source while it has no
            # reader. A retry must fail closed, not substitute fixture/cache data.
            parked = db.with_suffix(".parked")
            db.rename(parked)
            try:
                page.get_by_role("button", name="Refresh", exact=False).click()
                expect(page.get_by_text("Source unavailable", exact=True)).to_be_visible()
                expect(page.get_by_text("Read, never operate", exact=True)).to_have_count(0)
            finally:
                parked.rename(db)
            page.get_by_role("button", name="Retry read").click()
            expect(page.get_by_text("Read, never operate", exact=True)).to_be_visible()
            checks.append("missing source/hold/restore")
            # Freeze clock in this tab only, not SQLite timestamps or backend observations.
            page.clock.install()
            page.clock.fast_forward(70_000)
            expect(page.get_by_text("Refresh required", exact=True)).to_be_visible()
            page.get_by_role("button", name="Retry read").click()
            expect(page.get_by_text("Read, never operate", exact=True)).to_be_visible()
            checks += [
                "13 scoped list views",
                "persisted detail",
                "pagination",
                "filter/empty",
                "capabilities",
                "stale/refresh",
            ]
        elif width == 820:
            go("Attempts")
            page.get_by_role("list", name="Attempts records").get_by_role("button").first.click()
            expect(page.get_by_text("Fence generation", exact=True)).to_be_visible()
            shot()
            page.get_by_role("button", name="Open Runs", exact=False).click()
            expect(page.get_by_text("Specify workflow", exact=True)).to_be_visible()
            page.get_by_role("button", name="View Steps", exact=True).click()
            expect(page.get_by_text("Filtered to related records", exact=False)).to_be_visible()
            checks += ["run detail navigation", "relationship filter"]
        elif width == 390:
            go("Audit trail")
            expect(page.get_by_text("Access is restricted")).to_be_visible()
            expect(page.get_by_role("list", name="Audit trail records")).to_have_count(0)
            shot()
            checks.append("worker audit denied with no rows")
        else:
            tasks = page.get_by_label("Workspace view")
            for _ in range(12):
                page.keyboard.press("Tab")
                if tasks.evaluate("el => el===document.activeElement"):
                    break
            expect(tasks).to_be_focused()
            assert tasks.evaluate("el => el.matches(':focus-visible')")
            page.keyboard.press("Home")
            page.keyboard.press("ArrowDown")
            page.keyboard.press("Enter")
            expect(page.get_by_role("heading", level=1, name="Tasks")).to_be_focused()
            expect(page.get_by_role("list", name="Tasks records")).to_be_visible()
            shot()
            checks.append("320px keyboard navigation and reflow")
        ensure_safe()
        ctx.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--chromium", help="optional exact local browser binary; CI uses pinned Playwright"
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    shots = []
    checks = []
    with TemporaryDirectory(prefix="mandor-desk-check-") as raw, sync_playwright() as pw:
        db = Path(raw) / "source.sqlite"
        with SQLiteStore.open(db) as store:
            seed(store, incident=True)
            for i in range(16):
                store.create_task(
                    f"private-record-{i:03d}", PROJECT, "never render this private title"
                )
        before = db.read_bytes()
        browser = pw.chromium.launch(executable_path=args.chromium)
        for width, height, role, name in (
            (1366, 900, "auditor", "overview-desktop"),
            (820, 1180, "operator", "attempt-tablet"),
            (390, 844, "worker", "restricted-mobile"),
            (320, 800, "worker", "keyboard-small"),
        ):
            run_case(browser, db, width, height, role, name, args.output, shots, checks)
        assert db.read_bytes() == before
        version = browser.version
        browser.close()
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    manifest = {
        "evidence": "synthetic SQLite observed through the local read-only launcher",
        "release_authorized": False,
        "source_sha": sha,
        "run": os.getenv("GITHUB_RUN_ID"),
        "browser": version,
        "checks": checks,
        "screenshots": shots,
    }
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Local operator desk: {len(shots)} screenshots; no staging or release authorization.")


if __name__ == "__main__":
    main()
