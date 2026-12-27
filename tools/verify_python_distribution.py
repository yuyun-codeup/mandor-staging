"""Check both release archives without installing or extracting them."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import tarfile
import tomllib
from configparser import ConfigParser
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "mandor"


def one_archive(directory: Path, pattern: str) -> Path:
    matches = sorted(directory.glob(pattern))
    if len(matches) != 1:
        raise ValueError(f"Expected one archive matching {pattern}, found {len(matches)}")
    return matches[0]


def digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def verify_record(archive: ZipFile, record_path: str) -> None:
    """Bind the wheel inventory, lengths and SHA-256 digests to its actual bytes."""
    entries = archive.namelist()
    rows = csv.reader(io.StringIO(archive.read(record_path).decode("utf-8"), newline=""))
    seen: set[str] = set()
    for row in rows:
        if len(row) != 3:
            raise ValueError("Invalid RECORD row")
        name, checksum, size = row
        if name not in entries or name in seen:
            raise ValueError("Invalid RECORD file inventory")
        seen.add(name)
        if name == record_path:
            if checksum or size:
                raise ValueError("RECORD must not include its own digest or size")
            continue
        data = archive.read(name)
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        if checksum != f"sha256={digest}" or size != str(len(data)):
            raise ValueError("Invalid RECORD digest or size")
    if len(entries) != len(set(entries)) or seen != set(entries):
        raise ValueError("RECORD does not match wheel inventory")


def inspect_archives(directory: Path) -> dict[str, object]:
    with (ROOT / "pyproject.toml").open("rb") as file:
        project = tomllib.load(file)["project"]
    version = project["version"]
    src = ROOT / "src"
    sources = {file.relative_to(src).as_posix() for file in (src / PACKAGE).rglob("*.py")}
    wheel = one_archive(directory, "*.whl")
    sdist = one_archive(directory, "*.tar.gz")
    info = f"{PACKAGE}-{version}.dist-info/"
    if project["name"] != PACKAGE or not wheel.name.startswith(f"{PACKAGE}-{version}-"):
        raise ValueError("Unexpected canonical distribution or wheel name")
    if sdist.name != f"{PACKAGE}-{version}.tar.gz":
        raise ValueError("Unexpected source distribution name")
    with ZipFile(wheel) as archive:
        entries = archive.namelist()
        payload = {name for name in entries if not name.startswith(info)}
        if not sources or len(entries) != len(set(entries)) or payload != sources:
            raise ValueError("Wheel contents do not match the runtime Python package")
        verify_record(archive, info + "RECORD")
        metadata = BytesParser().parsebytes(archive.read(info + "METADATA"))
        for field, expected in {
            "Name": project["name"],
            "Version": version,
            "Requires-Python": project["requires-python"],
        }.items():
            if metadata[field] != expected:
                raise ValueError(f"Unexpected {field} in wheel metadata")

        # The core wheel stays dependency-free. Only explicit named extras may
        # require a dependency, and each extra must exactly match pyproject.
        extras = {name: set() for name in ("dev", "s3")}
        for entry in metadata.get_all("Requires-Dist", []):
            requirement, _, marker = entry.partition(";")
            group = next((name for name in extras if marker.strip().replace("'", '"')
                          == f'extra == "{name}"'), None)
            if group is None:
                raise ValueError("Wheel declares an unexpected or unconditional dependency")
            extras[group].add(requirement.strip())
        for name, declared in extras.items():
            if declared != set(project["optional-dependencies"][name]):
                raise ValueError("Wheel extra differs from project metadata")
        scripts = ConfigParser(interpolation=None)
        scripts.read_string(archive.read(info + "entry_points.txt").decode("utf-8"))
        if dict(scripts["console_scripts"]) != {"mandor": "mandor.cli:main"}:
            raise ValueError("Wheel must expose the Mandor command")

    with tarfile.open(sdist, "r:gz") as archive:
        prefix = f"{PACKAGE}-{version}/"
        expected = {prefix + "pyproject.toml", *(prefix + "src/" + name for name in sources)}
        files = {item.name for item in archive.getmembers() if item.isfile()}
        packaged_python = {name for name in files if name.startswith(prefix + "src/") and name.endswith(".py")}
        if packaged_python != {prefix + "src/" + name for name in sources}:
            raise ValueError("Source distribution contains unexpected runtime modules")
        if not expected <= files:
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
