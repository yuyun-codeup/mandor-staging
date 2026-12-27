"""Compare the user-facing Specify fixture from a locked checkout and an isolated wheel."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tests/fixtures/specify/workflow.yml"


def locate(binary: str) -> str:
    path = shutil.which(binary)
    if not path:
        raise ValueError(f"missing {binary}")
    return os.path.abspath(path)


def scenarios(command: list[str], cwd: Path, env: dict, source: bytes, storage: Path) -> list:
    storage.mkdir()

    def invoke(*args: str, data: bytes = b"", denial: str | None = None):
        result = subprocess.run([*command, *args], cwd=cwd, env=env, input=data,
                                capture_output=True, timeout=60, check=False)
        if result.returncode != (1 if denial is not None else 0):
            raise ValueError("owner fixture returned an unexpected status; diagnostics omitted")
        if denial is not None:
            if result.stdout or result.stderr.strip() != f"mandor: specify {denial}".encode():
                raise ValueError("unsafe public diagnostic")
            return None
        return json.loads(result.stdout)

    reports = []
    for choice, expected in (("pause", "PAUSED"), ("approve", "COMPLETED"), ("reject", "REJECTED")):
        report = invoke("specify", "demo", "--verdict", choice, data=source)
        if (report["state"] != expected or len(report["steps"]) != 6
                or report["evidence"] != "synthetic-only" or report["release_decision"] != "HOLD"
                or report["publish_authorized"] is not False):
            raise ValueError("unexpected simulation evidence")
        reports.append(report)
    bad = (b'{"schema_version":"1.0","workflow":{"id":"x","name":"X","version":"1.0.0"},'
           b'"steps":[{"id":"bad","type":"shell","run":"SHOULD_NEVER_EXECUTE"}]}')
    invoke("specify", "demo", data=bad, denial="unsupported_step_type")
    registry = str(storage / "plugins.sqlite")
    plugin = ("plugins", "--db", registry, "--project", "owner")
    scope = ("--registry", registry, "--project", "owner")
    target = ("--state", str(storage / "runs.sqlite"), "--run", "owner-run")
    installed = invoke(*plugin, "install", "specify")
    invoke("specify", "inspect", *scope, data=source, denial="not_enabled")
    if installed["enabled"] or not invoke(*plugin, "enable", "specify", "--expected", "1")["enabled"]:
        raise ValueError("invalid install/enable lifecycle")
    inspected = invoke("specify", "inspect", *scope, data=source)
    exported = invoke("specify", "export", *scope, data=source)
    saved = invoke("specify", "start", *scope, *target, "--config", "owner-v1",
                   data=json.dumps(exported).encode())
    reopened = invoke("specify", "status", *scope, *target)
    if (saved != reopened or reopened["fingerprint"] != inspected["fingerprint"]
            or reopened["state"] != "PAUSED" or reopened["current_step"] != "review-spec"
            or reopened["project_id"] != "owner" or reopened["config_revision_id"] != "owner-v1"):
        raise ValueError("invalid persisted scoped workflow status")
    ledger = storage / "receipts"
    ledger.mkdir(mode=0o700)
    artifact = storage / "owner-document.txt"
    artifact.write_bytes(b"owner acceptance document")
    pins = (*scope, "--ledger", str(ledger), "--run", "owner-run")
    observe = ("specify", "checkpoint", *pins, "--step", "specify", "--artifact", str(artifact))
    captured = invoke(*observe, data=source)
    if captured != invoke("specify", "checkpoints", *pins, data=json.dumps(exported).encode()):
        raise ValueError("checkpoint did not survive CLI reopen")
    if captured != invoke(*observe, data=source) or captured["next_phase"] != "plan":
        raise ValueError("checkpoint repeat or progress mismatch")
    artifact.write_bytes(b"changed")
    invoke(*observe, data=source, denial="checkpoint_conflict")
    invoke("specify", "validate-upstream", *scope, data=source, denial="pinned_specify_required")
    invoke(*plugin, "disable", "specify", "--expected", "2")
    invoke("specify", "status", *scope, *target, denial="not_enabled")
    return [*reports, reopened, captured]


def check(wheel: Path) -> dict:
    uv, uvx = locate("uv"), locate("uvx")
    if not wheel.is_file() or not wheel.name.startswith("mandor-") or wheel.suffix != ".whl":
        raise ValueError("expected one built Mandor wheel")
    source = SOURCE.read_bytes()
    with tempfile.TemporaryDirectory(prefix="mandor-specify-owner-") as tmp:
        base = Path(tmp)
        cwd = base / "empty"
        cwd.mkdir()
        env = {"PATH": os.defpath, "LANG": "C.UTF-8", "HOME": str(base),
               "UV_OFFLINE": "1", "UV_NO_ENV_FILE": "1", "PYTHONNOUSERSITE": "1",
               "UV_PYTHON_DOWNLOADS": "never", "UV_PYTHON": str(Path(sys.executable).resolve())}
        # Checkout dependencies must have been synced with uv sync --locked.
        first = scenarios([uv, "run", "--offline", "--locked", "mandor"], ROOT, env, source,
                          base / "source-state")
        second = scenarios([uvx, "--no-config", "--offline", "--from", str(wheel.resolve()), "mandor"],
                           cwd, {**env, "UV_CACHE_DIR": str(base / "cold")}, source,
                           base / "wheel-state")
        if first != second or any(cwd.iterdir()):
            raise ValueError("isolated tool differs or wrote into the working directory")
    return {"states": [s["state"] for s in first[:3]], "wheel": wheel.name,
            "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
            "fixture_fingerprint": second[0]["fingerprint"], "source_wheel_equal": True,
            "artifact_checkpoint_reopen": True, "registry_lifecycle": True, "export_reimport_reopen": True, "external_steps_denied": True,
            "publish_authorized": False, "release_decision": "HOLD"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("wheel", type=Path)
    print(json.dumps(check(parser.parse_args().wheel), sort_keys=True))
