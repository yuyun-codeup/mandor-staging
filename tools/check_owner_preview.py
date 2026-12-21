"""Smoke-test the same bundle launcher the owner runs; collect bounded visual evidence."""

from __future__ import annotations

import argparse
import json
import queue
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright

PORT = re.compile(r"http://127\.0\.0\.1:\d+/")
VIEWPORTS = {"desktop": (1366, 900), "narrow": (390, 844)}


def verify_negative_bundle(bundle: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="mandor-owner-negative-") as temporary:
        invalid = Path(temporary) / "corrupt"
        shutil.copytree(bundle, invalid)
        (invalid / "site/index.html").write_text("<html>corrupt fixture</html>", encoding="utf-8")
        for missing in (False, True):
            if missing:
                (invalid / "manifest.json").unlink()
            result = subprocess.run(
                [sys.executable, str(invalid / "serve_owner_preview.py"), "--port", "0"],
                capture_output=True, text=True, timeout=8, check=False,
            )
            assert result.returncode == 2 and not PORT.search(result.stdout)
            assert "Preview unavailable:" in result.stderr


def check_browser_view(browser, origin: str, output: Path, name: str, width: int, height: int) -> None:
    context = browser.new_context(viewport={"width": width, "height": height}, service_workers="block")
    unexpected = []

    def route_check(route):
        request = route.request
        if (request.method != "GET" or not request.url.startswith(origin)
                or request.resource_type not in {"document", "script", "stylesheet", "image"}):
            unexpected.append("Unexpected origin, method, or runtime data request")
            route.abort()
            return
        route.continue_()

    context.route("**/*", route_check)
    page = context.new_page()
    page.on("pageerror", lambda error: unexpected.append(str(error)))
    page.on("console", lambda message: unexpected.append(message.text)
            if message.type == "error" else None)
    response = page.goto(origin, wait_until="load")
    assert response is not None and response.status == 200
    assert "connect-src 'none'" in response.headers["content-security-policy"]
    expect(page.get_by_role("heading", name="Operator dashboard")).to_be_visible()
    picker = page.get_by_role("combobox", name="View state")
    page.keyboard.press("Tab")
    expect(picker).to_be_focused()
    picker.select_option("incident")
    expect(page.get_by_text("UNKNOWN dispatch outcome")).to_be_visible()
    page.screenshot(path=output / f"{name}-overview-incident.png", full_page=True)
    button = page.get_by_role("navigation", name="Operator views").get_by_role("button", name="Review and publish")
    button.press("Enter")
    expect(page.get_by_text("Target drift detected")).to_be_visible()
    expect(page.get_by_role("button", name="Approve publish")).to_be_disabled()
    page.screenshot(path=output / f"{name}-review-incident.png", full_page=True)
    picker.select_option("denied")
    expect(page.get_by_role("alert").get_by_text("Permission denied", exact=True)).to_be_visible()
    expect(page.locator("#operator-records")).to_have_count(0)
    assert not unexpected, unexpected
    for inaccessible in ("manifest.json", "notices/index.json", "OWNER-QUICKSTART.md", "assets/"):
        assert context.request.get(origin + inaccessible).status == 404
    context.close()


def check_browser(browser, origin: str, output: Path) -> None:
    for name, (width, height) in VIEWPORTS.items():
        check_browser_view(browser, origin, output, name, width, height)


def launch_and_check(bundle: Path, output: Path) -> str:
    lines: queue.Queue[str] = queue.Queue()
    with subprocess.Popen(
        [sys.executable, str(bundle / "serve_owner_preview.py"), "--port", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=bundle,
    ) as server:
        def capture():
            assert server.stdout is not None
            for line in server.stdout:
                lines.put(line)
            lines.put("")

        reader = Thread(target=capture, daemon=True)
        reader.start()
        try:
            origin = None
            for _ in range(5):
                line = lines.get(timeout=10)
                match = PORT.search(line)
                if match:
                    origin = match.group()
                    break
                if not line:
                    break
            assert origin and server.poll() is None, "verified loopback launcher did not start"
            with sync_playwright() as runtime:
                browser = runtime.chromium.launch()
                version = browser.version
                check_browser(browser, origin, output)
                browser.close()
        finally:
            server.terminate()
            server.wait(timeout=8)
            reader.join(timeout=2)
    return version


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    bundle, output = args.bundle.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    verify_negative_bundle(bundle)
    version = launch_and_check(bundle, output)
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    result = {
        "source_sha": manifest["source_sha"], "browser": f"Chromium {version}",
        "viewports": VIEWPORTS,
        "checks": ["verified owner launcher", "loopback-only and no runtime provider",
                   "operator overview and review incident smoke", "denied data suppressed",
                   "modified and missing-manifest bundles refused"],
        "scope": "owner local/fake smoke only; not an all-feature or staging certification",
    }
    (output / "smoke-manifest.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
