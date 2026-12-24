"""Exercise the actual shipped local launcher with a deliberately disposable SQLite source."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from mandor.dashboard._sample_data import PROJECT, RESTRICTED_MARKER
from mandor.dashboard.sample import SAMPLE_FILENAME
from mandor.plugins import PluginPrincipal, PluginRegistry, catalog_manifest
from mandor.project_access import ProjectAccessController, Role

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
def launcher(database, role, plugin=None, *, project=PROJECT, specify=None):
    with subprocess.Popen(
        [
            sys.executable,
            "-m",
            "mandor.dashboard",
            "--database",
            str(database),
            "--project",
            project,
            "--role",
            role,
            "--assets",
            str(ROOT / "ui/dashboard/reui-preview/dist-local"),
            *(["--plugin-state", str(plugin)] if plugin else []),
            *(["--specify-state", str(specify)] if specify else []),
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


def run_case(browser, db, width, height, role, name, output, shots, checks, plugin):
    with launcher(db, role, plugin if width == 820 else None) as (url, origin):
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
            # Install before navigation so React and its interval use the
            # same simulated browser clock. SQLite stays on real time.
            page.clock.install()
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
                "private-config-",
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
                    for state in ("active", "draft"):
                        page.get_by_label("Filter by status").select_option(state)
                        expect(rows.get_by_role("button")).to_have_count(1)
                        rows.get_by_role("button").click()
                        expect(page.get_by_text("Revision", exact=True)).to_be_visible()
                        expect(
                            page.get_by_role("button", name="Activate configuration")
                        ).to_be_disabled()
                        page.get_by_role("button", name="Back to records", exact=False).click()
                    checks.append("real active and draft config revisions")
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
            # An unexpected sidecar invalidates this frozen test input, so the
            # viewer must show no rows or cached values until the original is safe.
            sidecar = Path(str(db) + "-journal")
            sidecar.touch()
            try:
                page.get_by_role("button", name="Refresh", exact=False).click()
                expect(page.get_by_text("Source unavailable", exact=True)).to_be_visible()
                expect(page.get_by_text("Read, never operate", exact=True)).to_have_count(0)
            finally:
                sidecar.unlink()
            page.get_by_role("button", name="Retry read").click()
            expect(page.get_by_text("Read, never operate", exact=True)).to_be_visible()
            checks.append("unavailable snapshot/hold/restore")
            current = page.get_by_text("Read, never operate", exact=True)
            stale = page.get_by_text("Refresh required", exact=True)
            page.clock.fast_forward(45_000)
            expect(current).to_be_visible()
            expect(stale).to_have_count(0)
            page.clock.fast_forward(25_000)
            expect(stale).to_be_visible()
            expect(current).to_have_count(0)
            with page.expect_response(
                lambda res: res.url == origin + "/api/v1/overview", timeout=15_000
            ) as retried:
                page.get_by_role("button", name="Retry read").click()
            assert retried.value.status == 200
            expect(current).to_be_visible()
            expect(stale).to_have_count(0)
            checks += [
                "13 scoped list views",
                "persisted detail",
                "pagination",
                "filter/empty",
                "capabilities",
                "stale/refresh",
                "fresh before expiry, stale rows hidden, fresh GET on retry",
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
            go("Access & capabilities")
            expect(
                page.get_by_text("Fake tracker · Enabled · revision 2", exact=True)
            ).to_be_visible()
            assert "fixture://tracker" not in page.locator("body").inner_text()
            checks += ["run detail navigation", "relationship filter", "actual attached registry"]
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


def create_sample_via_cli(directory):
    try:
        result = subprocess.run(
            [sys.executable, "-m", "mandor.dashboard.sample", "--output-dir", str(directory)],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("Could not run the disposable sample command") from None
    if (
        result.returncode != 0
        or result.stderr
        or "synthetic, sealed, local only" not in result.stdout
        or str(directory) in result.stdout
    ):
        raise RuntimeError("The sample command did not produce a safe success receipt")
    database = directory / SAMPLE_FILENAME
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(database.stat().st_mode) == 0o400
    assert [file.name for file in directory.iterdir()] == [SAMPLE_FILENAME]
    return database


def source_tree(directory):
    return {
        str(entry.relative_to(directory)): (
            stat.S_IMODE(entry.stat().st_mode),
            entry.read_bytes() if entry.is_file() else None,
        )
        for entry in directory.rglob("*")
    }


def run_foreign_case(browser, database):
    absent = "project-not-in-this-synthetic-snapshot"
    with launcher(database, "auditor", project=absent) as (url, origin):
        context = browser.new_context(service_workers="block")
        unexpected = []

        def guard(route):
            request = route.request
            parts = urlsplit(request.url)
            if (
                parts.scheme != "http"
                or "http://" + parts.netloc != origin
                or request.method != "GET"
            ):
                unexpected.append(True)
                route.abort()
            else:
                route.continue_()

        context.route("**/*", guard)
        page = context.new_page()
        with page.expect_response(
            lambda res: res.url == origin + "/api/v1/overview", timeout=15_000
        ) as response:
            page.goto(url, timeout=15_000)
        assert response.value.status == 403
        expect(page.get_by_text("Access is restricted")).to_be_visible()
        expect(page.get_by_text("Read, never operate", exact=True)).to_have_count(0)
        expect(page.get_by_role("list", name="Tasks records")).to_have_count(0)
        safe_text = page.locator("body").inner_text()
        for marker in (absent, PROJECT, "preview-other", RESTRICTED_MARKER, str(database)):
            assert marker not in safe_text
        assert not unexpected
        context.close()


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
        db = create_sample_via_cli(Path(raw) / "sample")
        plugin = Path(raw) / "plugins.sqlite"
        policy = ProjectAccessController()
        policy.register_project(PROJECT)
        admin = PluginPrincipal(PROJECT, "fixture-admin", Role.PROJECT_ADMIN)
        with PluginRegistry(plugin, access=policy) as registry:
            registry.install(
                admin,
                PROJECT,
                catalog_manifest("fake-tracker"),
                {"fixture_ref": "fixture://tracker/ready"},
            )
            registry.change(admin, PROJECT, "fake-tracker", "enable", expected_revision=1)
        with closing(sqlite3.connect(plugin)) as conn:
            assert conn.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
        plugin.chmod(0o400)
        before = source_tree(Path(raw))
        browser = pw.chromium.launch(executable_path=args.chromium)
        for width, height, role, name in (
            (1366, 900, "auditor", "overview-desktop"),
            (820, 1180, "operator", "attempt-tablet"),
            (390, 844, "worker", "restricted-mobile"),
            (320, 800, "worker", "keyboard-small"),
        ):
            run_case(browser, db, width, height, role, name, args.output, shots, checks, plugin)
        run_foreign_case(browser, db)
        assert before == source_tree(Path(raw))
        checks += [
            "explicit CLI-created sealed synthetic sample",
            "absent project denied with no data",
            "sample database and file tree unchanged after browser checks",
        ]
        version = browser.version
        browser.close()
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    manifest = {
        "evidence": "synthetic SQLite observed through the local read-only launcher",
        "release_authorized": False,
        "sample_scope": "synthetic-local-only",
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
