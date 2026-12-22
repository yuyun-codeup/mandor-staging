"""Check both release archives without installing or extracting them."""

from __future__ import annotations

import argparse
import hashlib
import json
import tarfile
import tomllib
from configparser import ConfigParser
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "mandor_lab"


def one_archive(directory: Path, pattern: str) -> Path:
    matches = sorted(directory.glob(pattern))
    if len(matches) != 1:
        raise ValueError(f"Expected one archive matching {pattern}, found {len(matches)}")
    return matches[0]


def digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def inspect_archives(directory: Path) -> dict[str, object]:
    with (ROOT / "pyproject.toml").open("rb") as file:
        project = tomllib.load(file)["project"]
    version = project["version"]
    src = ROOT / "src"
    sources = {file.relative_to(src).as_posix() for file in (src / PACKAGE).rglob("*.py")}
    wheel = one_archive(directory, "*.whl")
    sdist = one_archive(directory, "*.tar.gz")
    info = f"{PACKAGE}-{version}.dist-info/"
    with ZipFile(wheel) as archive:
        entries = archive.namelist()
        payload = {name for name in entries if not name.startswith(info)}
        if not sources or len(entries) != len(set(entries)) or payload != sources:
            raise ValueError("Wheel contents do not match the runtime Python package")
        metadata = BytesParser().parsebytes(archive.read(info + "METADATA"))
        for field, expected in {
            "Name": project["name"],
            "Version": version,
            "Requires-Python": project["requires-python"],
        }.items():
            if metadata[field] != expected:
                raise ValueError(f"Unexpected {field} in wheel metadata")

        dependencies = set()
        for entry in metadata.get_all("Requires-Dist", []):
            requirement, _, marker = entry.partition(";")
            if marker.strip() not in {'extra == "dev"', "extra == 'dev'"}:
                raise ValueError("Wheel declares a non-development dependency")
            dependencies.add(requirement.strip())
        if dependencies != set(project["optional-dependencies"]["dev"]):
            raise ValueError("Wheel development extra differs from project metadata")
        scripts = ConfigParser(interpolation=None)
        scripts.read_string(archive.read(info + "entry_points.txt").decode("utf-8"))
        if dict(scripts["console_scripts"]) != {"mandor": "mandor_lab.cli:main"}:
            raise ValueError("Wheel must expose the Mandor command")

    with tarfile.open(sdist, "r:gz") as archive:
        prefix = f"{PACKAGE}-{version}/"
        expected = {prefix + "pyproject.toml", *(prefix + "src/" + name for name in sources)}
        if not expected <= {item.name for item in archive.getmembers() if item.isfile()}:
            raise ValueError("Source distribution is missing build inputs")
    return {
        "distribution": project["name"],
        "version": version,
        "runtime_modules": len(sources),
        "wheel_sha256": digest(wheel),
        "sdist_sha256": digest(sdist),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist_directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(inspect_archives(args.dist_directory), sort_keys=True))


if __name__ == "__main__":
    main()
