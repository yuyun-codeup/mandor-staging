"""Exercise the joined local ReUI view with the canonical Specify fixture.

This is fixture-only visual evidence. It never contacts a provider, executes an
external agent or command, or authorizes a release.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from check_local_operator_desk import launcher
from playwright.sync_api import expect, sync_playwright

from mandor.plugins import PluginPrincipal, PluginRegistry, catalog_manifest
from mandor.project_access import ProjectAccessController, Role
from mandor.specify.runtime import SpecifyWorkflows
from mandor.storage.sqlite import SQLiteStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/specify/workflow.yml"
PROJECT = "private-owner-scope"
RUN = "private-paused-run"


def _seal_copy(source: Path, dest: Path) -> Path:
    """Create a closed, immutable backup without touching the source."""
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original,
        closing(sqlite3.connect(dest)) as copy,
    ):
        original.backup(copy)
        assert copy.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
        assert copy.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    dest.chmod(0o400)
    return dest


def _create_joined_fixture(raw: Path) -> tuple[Path, Path, Path, Path]:
    """Build the same three-store fixture used by the joined-desk contract test."""
    core, registry, workflows = (
        raw / name for name in ("core.sqlite", "registry.sqlite", "workflows.sqlite")
    )
    sealed = raw / "sealed"
    sealed.mkdir()
    other = "private-other-scope"
    with SQLiteStore.open(core) as store:
        for project, runs in (
            (PROJECT, (RUN, "private-unmatched")),
            (other, ("private-foreign-run",)),
        ):
            store.create_project(project, "private-label")
            task = f"{project}-task"
            store.create_task(task, project, "private-title")
            for run_id in runs:
                store.create_run(run_id, project, task, workflow_id="feature", state="running")

    access = ProjectAccessController()
    access.register_project(PROJECT)
    admin = PluginPrincipal(PROJECT, "local-admin", Role.PROJECT_ADMIN)
    operator = PluginPrincipal(PROJECT, "local-operator", Role.OPERATOR)
    with PluginRegistry(registry, access=access) as plugins:
        plugins.install(admin, PROJECT, catalog_manifest("specify"), {})
        plugins.change(admin, PROJECT, "specify", "enable", expected_revision=1)
        with SpecifyWorkflows(workflows, registry=plugins, access=access) as engine:
            started = engine.start(
                operator, PROJECT, RUN, config_revision_id="private-config", read=FIXTURE.read_bytes
            )
            assert started["state"] == "PAUSED"
            assert started["current_step"] == "review-spec"
            assert started["release_decision"] == "HOLD"
            assert started["publish_authorized"] is False

    core_copy = _seal_copy(core, sealed / "core.sqlite")
    enabled_copy = _seal_copy(registry, sealed / "enabled.sqlite")
    flow_copy = _seal_copy(workflows, sealed / "workflows.sqlite")
    with PluginRegistry(registry, access=access) as plugins:
        plugins.change(admin, PROJECT, "specify", "disable", expected_revision=2)
    disabled_copy = _seal_copy(registry, sealed / "disabled.sqlite")
    return core_copy, enabled_copy, disabled_copy, flow_copy


def _guard(context, origin: str, errors: list[str]) -> None:
    """Keep the browser fixture loopback-only and read-only."""
    def route_handler(route):
        request = route.request
        parts = urlsplit(request.url)
        if (
            parts.scheme != "http"
            or "http://" + parts.netloc != origin
            or request.method != "GET"
            or request.resource_type
            not in ("document", "script", "stylesheet", "fetch", "image")
        ):
            errors.append("Unexpected origin, method or resource")
            route.abort()
        else:
            route.continue_()

    context.route("**/*", route_handler)


def _open_run(page):
    page.get_by_role("navigation", name="Workspace navigation").get_by_role(
        "button", name="Runs", exact=True
    ).click()
    expect(page.get_by_role("heading", level=1, name="Runs")).to_be_visible()
    records = page.get_by_role("list", name="Runs records")
    expect(records).to_be_visible()
    records.get_by_role("button").first.click()
    expect(page.get_by_text("RECORD DETAIL", exact=True)).to_be_visible()


def _safe_body(page) -> str:
    body = page.locator("body").inner_text()
    for marker in (
        PROJECT,
        "private-other-scope",
        "private-paused-run",
        "private-unmatched",
        "private-config",
        "review-spec",
        "Describe what",
        "speckit.",
        "fixture_ref",
    ):
        assert marker not in body
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    return body


def _run_visual(browser, core: Path, enabled: Path, disabled: Path, flow: Path, output: Path):
    checks: list[str] = []
    screenshots: list[dict[str, object]] = []

    with launcher(core, "operator", enabled, project=PROJECT, specify=flow) as (url, origin):
        context = browser.new_context(
            viewport={"width": 820, "height": 1180},
            reduced_motion="reduce",
            service_workers="block",
        )
        errors: list[str] = []
        _guard(context, origin, errors)
        page = context.new_page()
        page.on("pageerror", lambda _: errors.append("Browser script error"))
        page.goto(url, wait_until="domcontentloaded")
        expect(page.get_by_role("heading", name="Local SQLite")).to_be_visible()
        _open_run(page)
        expect(page.get_by_text("Specify workflow", exact=True)).to_be_visible()
        expect(page.get_by_text("Recorded simulation: PAUSED.", exact=False)).to_be_visible()
        steps = page.locator("ol li")
        expect(steps).to_have_count(6)
        expect(steps.nth(0)).to_have_text("Step 1: SIMULATED")
        expect(steps.nth(5)).to_have_text("Step 6: PENDING")
        expect(page.get_by_text("release stays HOLD", exact=False)).to_be_visible()
        _safe_body(page)
        assert not errors, errors
        path = output / "joined-specify-observed.png"
        page.screenshot(path=str(path), animations="disabled")
        screenshots.append(
            {
                "file": path.name,
                "viewport": [820, 1180],
                "role": "operator",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
        checks.append("enabled project-bound run displays six Specify states")
        context.close()

    with launcher(core, "operator", disabled, project=PROJECT, specify=flow) as (url, origin):
        context = browser.new_context(
            viewport={"width": 820, "height": 1180},
            reduced_motion="reduce",
            service_workers="block",
        )
        errors = []
        _guard(context, origin, errors)
        page = context.new_page()
        page.on("pageerror", lambda _: errors.append("Browser script error"))
        page.goto(url, wait_until="domcontentloaded")
        _open_run(page)
        expect(page.get_by_text("Specify workflow", exact=True)).to_be_visible()
        expect(
            page.get_by_text(
                "No readable, project-bound preview is available for this run.", exact=True
            )
        ).to_be_visible()
        expect(page.locator("ol li")).to_have_count(0)
        expect(page.get_by_text("Recorded simulation:", exact=False)).to_have_count(0)
        _safe_body(page)
        assert not errors, errors
        path = output / "joined-specify-disabled.png"
        page.screenshot(path=str(path), animations="disabled")
        screenshots.append(
            {
                "file": path.name,
                "viewport": [820, 1180],
                "role": "operator",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
        checks.append("disabled Specify binding is fail-closed with no steps")
        context.close()

    with launcher(core, "auditor", enabled, project="private-foreign-scope", specify=flow) as (
        url,
        origin,
    ):
        context = browser.new_context(service_workers="block")
        errors = []
        _guard(context, origin, errors)
        page = context.new_page()
        page.on("pageerror", lambda _: errors.append("Browser script error"))
        with page.expect_response(
            lambda response: response.url == origin + "/api/v1/overview", timeout=15_000
        ) as response:
            page.goto(url, wait_until="domcontentloaded")
        assert response.value.status == 403
        expect(page.get_by_text("Access is restricted")).to_be_visible()
        expect(page.get_by_text("Recorded simulation:", exact=False)).to_have_count(0)
        assert not errors, errors
        checks.append("foreign project is denied before Specify data is exposed")
        context.close()

    return checks, screenshots


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--chromium", help="optional exact local browser binary")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(prefix="mandor-joined-specify-") as raw, sync_playwright() as pw:
        core, enabled, disabled, flow = _create_joined_fixture(Path(raw))
        browser = pw.chromium.launch(executable_path=args.chromium)
        checks, screenshots = _run_visual(browser, core, enabled, disabled, flow, args.output)
        version = browser.version
        browser.close()

    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    manifest = {
        "evidence": "canonical joined Specify fixture through the local ReUI launcher",
        "release_authorized": False,
        "sample_scope": "synthetic-local-only",
        "source_sha": sha,
        "run": os.getenv("GITHUB_RUN_ID"),
        "browser": version,
        "checks": checks,
        "screenshots": screenshots,
    }
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(
        f"Joined Specify visual evidence: {len(screenshots)} screenshots; "
        "no staging or release authorization."
    )


if __name__ == "__main__":
    main()
