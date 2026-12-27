"""Owner-recorded artifact receipts. Recording is not executing or approving a phase."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from mandor.sandbox_config import read_json, write_new_json

from .codec import reject
from .definition import PIN, ImportedWorkflow, identifier

# SHA-256 of the canonical export of github/spec-kit v1.5.1's reviewed bundled flow.
CANONICAL = "8a89928b9564fe3ff9edc3fc574e7209894a0c79dd1ebffe3e93f5f7747c8ba5"
CAP = 16 * 1024 * 1024


def validate_upstream(flow: ImportedWorkflow) -> dict:
    """Run the installed official parser only on the exact pinned canonical document."""
    canonical = flow.export_json()
    if hashlib.sha256(canonical.encode()).hexdigest() != CANONICAL:
        reject("upstream_fixture_not_pinned")
    try:
        dist = distribution("specify-cli")
        direct = json.loads(dist.read_text("direct_url.json") or "{}")
        valid = (dist.version == "1.5.1" and
                 direct.get("url", "").removesuffix(".git") == "https://github.com/github/spec-kit"
                 and direct.get("vcs_info", {}).get("vcs") == "git"
                 and direct.get("vcs_info", {}).get("commit_id") == PIN)
    except (PackageNotFoundError, OSError, ValueError, AttributeError):
        valid = False
    if not valid:
        reject("pinned_specify_required")
    try:
        from specify_cli.workflows.engine import WorkflowDefinition, validate_workflow

        parsed = WorkflowDefinition.from_string(canonical)
        matches = (not validate_workflow(parsed) and parsed.id == flow.workflow_id
                   and parsed.version == flow.version and parsed.schema_version == "1.0"
                   and [item["id"] for item in parsed.steps] == [item.id for item in flow.steps])
    except Exception:  # noqa: BLE001 - do not expose installed path or authoring content.
        reject("upstream_validation_failed")
    if not matches:
        reject("upstream_validation_failed")
    return {"source": "installed_upstream_parser", "upstream_commit": PIN, "version": "1.5.1",
            "workflow_id": flow.workflow_id, "fingerprint": flow.fingerprint,
            "steps_validated": len(flow.steps), "upstream_steps_executed": 0,
            "publish_authorized": False, "release_authorized": False}


def _artifact(path: Path) -> tuple[str, int]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        meta = os.fstat(handle.fileno())
        if not stat.S_ISREG(meta.st_mode) or not 0 < meta.st_size <= CAP:
            reject("invalid_artifact")
        digest = hashlib.sha256()
        count = 0
        while chunk := handle.read(65536):
            count += len(chunk)
            if count > CAP:
                reject("invalid_artifact")
            digest.update(chunk)
        end = os.fstat(handle.fileno())
        if (count != meta.st_size or meta.st_size != end.st_size
                or (meta.st_mtime_ns, meta.st_ctime_ns) != (end.st_mtime_ns, end.st_ctime_ns)):
            reject("artifact_changed")
    return digest.hexdigest(), count


def _put(path: Path, record: dict) -> None:
    try:
        write_new_json(path, record)
    except FileExistsError:
        actual = read_json(path)
        # JSON comparison also distinguishes true from 1 (Python dict equality does not).
        if json.dumps(actual, sort_keys=True) != json.dumps(record, sort_keys=True):
            reject("checkpoint_conflict")


def checkpoints(flow: ImportedWorkflow, *, project: str, run: str, revision: int,
                current_revision: Callable[[], int], ledger: Path, step: str | None = None,
                artifact: Path | None = None) -> dict:
    run = identifier(run)
    meta = ledger.lstat()
    if (not stat.S_ISDIR(meta.st_mode) or meta.st_mode & 0o077
            or meta.st_uid != os.getuid()):
        reject("private_ledger_required")
    phases = [item.id for item in flow.steps if item.kind == "phase"]
    if step is not None and (step not in phases or artifact is None):
        reject("phase_step_required")
    bind = {"schema": "mandor.specify.owner.v1", "project_id": project, "run_id": run,
            "workflow_id": flow.workflow_id, "fingerprint": flow.fingerprint,
            "plugin_revision": revision}
    marker = ledger / "binding.json"
    if current_revision() != revision:
        reject("binding_changed")
    if marker.exists() or marker.is_symlink():
        actual = read_json(marker)
        if json.dumps(actual, sort_keys=True) != json.dumps(bind, sort_keys=True):
            reject("ledger_binding_mismatch")
    elif any(ledger.iterdir()):
        reject("private_empty_ledger_required")
    elif step is None:
        reject("ledger_not_started")
    records = []
    gap = False
    for name in phases:
        path = ledger / f"phase-{name}.json"
        if name == step and artifact is not None:
            if gap:
                reject("earlier_phase_missing")
            digest, size = _artifact(artifact)
            if current_revision() != revision:
                reject("binding_changed")
            _put(marker, bind)
            _put(path, {**bind, "step": name, "sha256": digest, "bytes": size})
        if not path.exists() and not path.is_symlink():
            gap = True
            continue
        record = read_json(path)
        if (gap or type(record) is not dict or record.keys() != bind.keys() | {"step","sha256","bytes"}
                or any(type(record[k]) is not type(v) or record[k] != v for k, v in bind.items())
                or record["step"] != name or type(record["sha256"]) is not str
                or not re.fullmatch("[0-9a-f]{64}", record["sha256"])
                or type(record["bytes"]) is not int or not 0 < record["bytes"] <= CAP):
            reject("invalid_receipt")
        records.append({"step": name, "sha256": record["sha256"], "bytes": record["bytes"]})
    if current_revision() != revision:
        reject("binding_changed")
    return {**bind, "source": "operator_local_artifact", "recorded": records,
            "next_phase": phases[len(records)] if len(records) < len(phases) else None,
            "total_phases": len(phases), "steps_executed": 0, "gates_approved": 0,
            "publish_authorized": False, "release_authorized": False}
