"""Build an unpublished, fixture-only owner preview bundle from tracked Git HEAD."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import venv
from pathlib import Path
from zipfile import ZipFile

from serve_owner_preview import bundle_hashes

ROOT = Path(__file__).resolve().parents[1]
INPUTS = (
    "pyproject.toml", "src", "tools/dashboard_operator_fixture.py",
    "tools/serve_owner_preview.py", "docs/owner-preview.md", "ui/dashboard/reui-preview",
)
NOTICE_STEMS = {"license", "licence", "copying", "notice"}


def _run(*args: str, cwd: Path = ROOT) -> None:
    subprocess.run(args, cwd=cwd, check=True)


def _version(*args: str, cwd: Path = ROOT) -> str:
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def _notices(dashboard: Path, dest: Path) -> None:
    """Preserve notices distributed with installed, lockfile-resolved packages."""
    packages = json.loads((dashboard / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    index = []
    for name, fields in sorted(packages.items()):
        if not name.startswith("node_modules/"):
            continue
        pkg = dashboard / name
        if not pkg.is_dir():
            continue
        found = []
        for source in sorted(pkg.iterdir()):
            if source.is_file() and source.stem.lower() in NOTICE_STEMS:
                relative = Path(name).relative_to("node_modules") / source.name
                target = dest / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                found.append(relative.as_posix())
        if found:
            index.append({"package_path": name, "version": fields["version"], "notices": found})
    if not index or not any(item["package_path"] == "node_modules/react" for item in index):
        raise ValueError("dependency notices are missing")
    (dest / "index.json").write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")


def _copy_dist(dist: Path, site: Path) -> None:
    """Copy only Vite's concrete HTML/assets and the vendored ReUI notice."""
    site.mkdir()
    for name in ("index.html", "fixture-preview.html", "licenses/reui-MIT.txt"):
        target = site / name
        target.parent.mkdir(exist_ok=True)
        shutil.copyfile(dist / name, target)
    assets = site / "assets"
    assets.mkdir()
    allowed = {".css", ".js"}
    files = sorted((dist / "assets").iterdir())
    if not files or {item.suffix for item in files} != allowed:
        raise ValueError("unexpected build assets")
    for item in files:
        if not item.is_file() or item.is_symlink():
            raise ValueError("unsupported build asset")
        shutil.copyfile(item, assets / item.name)


def build(output: Path) -> None:
    if output.exists() or output.is_symlink():
        raise ValueError("output already exists; choose a new directory")
    if not output.parent.is_dir():
        raise ValueError("output parent must be an existing directory")
    node, npm, git = map(shutil.which, ("node", "npm", "git"))
    if not node or not npm or not git:
        raise ValueError("Git, Node and npm are required")
    source = _version(git, "rev-parse", "HEAD")
    node_version = _version(node, "--version")
    if int(node_version.removeprefix("v").split(".")[0]) != 24:
        raise ValueError("the verified preview build requires Node 24")
    if sys.version_info < (3, 11):
        raise ValueError("Python 3.11 or later is required")

    with tempfile.TemporaryDirectory(prefix=".mandor-preview-build-", dir=output.parent) as temporary:
        workspace = Path(temporary)
        checkout, bundle = workspace / "checkout", workspace / "bundle"
        archive = workspace / "tracked.zip"
        _run(git, "archive", "--format=zip", f"--output={archive}", source, "--", *INPUTS)
        with ZipFile(archive) as tracked:
            tracked.extractall(checkout)
        dashboard = checkout / "ui/dashboard/reui-preview"
        venv.EnvBuilder(with_pip=True).create(workspace / "python")
        python = workspace / "python" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        _run(str(python), "-m", "pip", "--isolated", "install", "--no-deps", ".", cwd=checkout)
        fixture = dashboard / "src/operator-fixture.generated.json"
        with fixture.open("w", encoding="utf-8") as target:
            subprocess.run(
                [str(python), str(checkout / "tools/dashboard_operator_fixture.py")],
                cwd=checkout, stdout=target, check=True,
            )
        _run(npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund", cwd=dashboard)
        _run(npm, "run", "typecheck", cwd=dashboard)
        _run(npm, "run", "build", cwd=dashboard)
        bundle.mkdir()
        _copy_dist(dashboard / "dist", bundle / "site")
        _notices(dashboard, bundle / "notices")
        shutil.copyfile(checkout / "tools/serve_owner_preview.py", bundle / "serve_owner_preview.py")
        shutil.copyfile(checkout / "docs/owner-preview.md", bundle / "OWNER-QUICKSTART.md")
        manifest = {
            "schema_version": 1, "scope": "local/fake", "source_sha": source,
            "entry_point": "site/index.html",
            "python": _version(str(python), "--version"),
            "node": node_version, "npm": _version(npm, "--version", cwd=dashboard),
            "files": bundle_hashes(bundle),
        }
        (bundle / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        _run(str(python), str(bundle / "serve_owner_preview.py"), "--check", cwd=bundle)
        if output.exists() or output.is_symlink():
            raise ValueError("output already exists; choose a new directory")
        bundle.rename(output)
    print(f"Bundle ready: {output}")
    print(f"Run: python \"{output / 'serve_owner_preview.py'}\"")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="new bundle directory")
    args = parser.parse_args()
    try:
        build(args.output.absolute())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Preview build failed: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
