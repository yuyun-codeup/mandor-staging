"""Exercise the production read-only launcher with a synthetic sandbox observation."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from check_joined_specify_desk import _guard
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--chromium")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        config = {
            "project_id": "fixture-sandbox",
            "owner": "private-example",
            "repo": "qa",
            "repository_id": 11,
            "head_sha": "d" * 40,
            "branch": "main",
            "workflow_id": 101,
        }
        cfg, obs = folder / "config.json", folder / "result.json"
        cfg.write_text(json.dumps(dict(schema="mandor.sandbox.config.v1", **config)))
        obs.write_text(
            json.dumps(
                dict(
                    schema="mandor.sandbox.observation.v1",
                    source="github-actions",
                    **config,
                    workflow_path=".github/workflows/mandor-sandbox-acceptance.yml",
                    run_id=812,
                    run_attempt=2,
                    state="succeeded",
                    reason="acceptance_job_passed",
                    publish_authorized=False,
                    release_authorized=False,
                )
            )
        )
        base = [
            sys.executable,
            "-m",
            "mandor.dashboard",
            "--sandbox-observation",
            str(obs),
            "--sandbox-config",
            str(cfg),
            "--role",
            "auditor",
            "--expected-run-id",
            "812",
            "--expected-attempt",
            "2",
            "--project",
            "fixture-sandbox",
            "--assets",
            str(ROOT / "ui/dashboard/reui-preview/dist-local"),
        ]
        wrong = base.copy()
        wrong[wrong.index("fixture-sandbox")] = "different-project"
        denied = subprocess.run(wrong, check=False, capture_output=True, timeout=10)
        assert denied.returncode == 2 and not denied.stdout
        with subprocess.Popen(base, stdout=subprocess.PIPE, text=True) as server:
            try:
                url = server.stdout.readline().strip().split()[-1]
                origin = "http://" + urlsplit(url).netloc
                assert origin.startswith("http://127.0.0.1:") and "/sandbox#session=" in url
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path=args.chromium)
                    reports = []
                    for width in (390, 1366):
                        ctx = browser.new_context(
                            viewport={"width": width, "height": 900},
                            reduced_motion="reduce",
                            service_workers="block",
                        )
                        errors = []
                        _guard(ctx, origin, errors)
                        page = ctx.new_page()
                        page.on("pageerror", lambda _, log=errors: log.append("Browser error"))
                        page.goto(url)
                        expect(
                            page.get_by_role("heading", name="Sandbox observation")
                        ).to_be_visible()
                        expect(page.get_by_text("Succeeded", exact=True)).to_be_visible()
                        expect(page.get_by_text("Release on hold")).to_be_visible()
                        assert not errors and "#" not in page.url
                        assert "private-example" not in page.locator("body").inner_text()
                        assert page.evaluate(
                            "document.documentElement.scrollWidth <= innerWidth + 1"
                        )
                        image = args.output / f"observation-{width}.png"
                        page.screenshot(path=str(image), animations="disabled")
                        reports.append(
                            {
                                "width": width,
                                "role": "auditor",
                                "file": image.name,
                                "sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
                            }
                        )
                        ctx.close()
                    clean = browser.new_context(service_workers="block")
                    page = clean.new_page()
                    page.goto(origin + "/sandbox")
                    expect(page.get_by_role("alert")).to_contain_text("Report unavailable")
                    expect(page.get_by_text("Succeeded", exact=True)).to_have_count(0)
                    browser.close()
                (args.output / "manifest.json").write_text(
                    json.dumps(
                        {
                            "classification": "synthetic_browser_only",
                            "shots": reports,
                            "source_revision": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
                            ).strip(),
                            "github_run_id": os.environ.get("GITHUB_RUN_ID"),
                            "live_provider_verified": False,
                            "release_authorized": False,
                        },
                        indent=2,
                    )
                )
            finally:
                server.terminate()
                server.wait(timeout=5)


if __name__ == "__main__":
    main()
