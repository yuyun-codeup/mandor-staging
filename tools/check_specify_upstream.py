"""Opt-in developer parity probe; use ONLY the pinned upstream and its fixed, trusted fixture.

This is not installed in the Mandor wheel. Never give a submitted workflow to the upstream
runtime: this probe compares parsing/validation metadata, not execution, auth, or readiness.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from importlib.metadata import distribution
from pathlib import Path

from mandor.specify import import_workflow
from mandor.specify.definition import PIN

SHA = "dc0409237d62f267b2d496022cbafadb1fcebe2c1335127fead51dbcd5acbd84"
RECIPE = Path(__file__).resolve().parents[1] / "tests/fixtures/specify/workflow.yml"


def check() -> dict:
    installed = distribution("specify-cli")
    direct = json.loads(installed.read_text("direct_url.json") or "{}")
    if (installed.version != "1.5.1" or direct.get("vcs_info", {}).get("commit_id") != PIN
            or direct.get("url", "").removesuffix(".git") != "https://github.com/github/spec-kit"):
        raise ValueError("unverified pinned Specify distribution")
    raw = RECIPE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA:
        raise ValueError("upstream fixture digest mismatch")
    from specify_cli.workflows.engine import WorkflowDefinition, validate_workflow

    imported = import_workflow(raw)
    for source in (raw.decode("utf-8"), imported.export_json()):
        parsed = WorkflowDefinition.from_string(source)
        if (validate_workflow(parsed) or parsed.id != imported.workflow_id
                or parsed.version != imported.version or parsed.schema_version != "1.0"
                or [s["id"] for s in parsed.steps] != [s.id for s in imported.steps]):
            raise ValueError("upstream parser/validator disagreement")
    with tempfile.TemporaryDirectory(prefix="mandor-specify-validation-") as directory:
        root = Path(directory)
        db = str(root / "plugins.sqlite")
        cmd = [sys.executable, "-I", "-m", "mandor"]
        scoped = ["plugins", "--project", "owner", "--db", db]
        for argv in (scoped + ["install", "specify"],
                     scoped + ["enable", "specify", "--expected", "1"]):
            subprocess.run(cmd + argv, cwd=root, check=True, capture_output=True, timeout=20)
        result = subprocess.run(
            cmd + ["specify", "validate-upstream", "--project", "owner", "--registry", db],
            input=raw, check=True, capture_output=True, cwd=root, timeout=20,
        )
        operator_report = json.loads(result.stdout)
    if (operator_report["steps_validated"] != len(imported.steps)
            or operator_report["upstream_steps_executed"] != 0 or operator_report["release_authorized"]):
        raise ValueError("installed validator disagreement")
    return {"owner_validator": operator_report, "source_commit": PIN, "fixture_sha256": SHA, "specify_cli": installed.version,
            "workflow_version": imported.version, "schema": "1.0", "steps": len(imported.steps),
            "original_and_export_valid": True, "upstream_steps_executed": 0,
            "release_decision": "HOLD", "publish_authorized": False}


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("No paths or submitted workflows are accepted.")
    print(json.dumps(check(), sort_keys=True))
