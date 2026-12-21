import json
import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "tools/dashboard_runs_fixture.py"
FIXTURE = ROOT / "ui/dashboard/reui-preview/src/runs.v1.json"


def test_scoped_runs_match_bundled_fixture():
    fixture = runpy.run_path(str(GENERATOR))["build_fixture"]()
    assert fixture == json.loads(FIXTURE.read_text(encoding="utf-8"))
    for name, ids in (
        ("healthy", ["run_024", "run_023"]),
        ("incident", ["run_024", "run_023", "run_022"]),
    ):
        assert [row["run_id"] for row in fixture[name]] == ids
        assert all(set(row) == {"run_id", "workflow_id", "state"} for row in fixture[name])
    assert fixture["incident"][-1]["state"] == "running"


@pytest.mark.parametrize(
    "case", ["denied", "wrong_scope", "wrong_kind", "overflow", "attempt_state"]
)
def test_reject_invalid_run_snapshot(case):
    module = runpy.run_path(str(GENERATOR))
    project, limit = module["PROJECT"], module["MAX_RUNS"] + 1
    row = {
        "kind": "attempt" if case == "wrong_kind" else "run",
        "project_id": "other" if case == "wrong_scope" else project,
        "values": {
            "run_id": "run_024", "workflow_id": "feature-build",
            "state": "unknown" if case == "attempt_state" else "running",
        },
    }
    transport = Mock()
    transport.handle.return_value = (
        {"ok": False} if case == "denied" else
        {"ok": True, "data": {"items": [row] * (limit if case == "overflow" else 1)}}
    )
    with pytest.raises(ValueError):
        module["read_runs"](transport)
    transport.handle.assert_called_once_with({
        "kind": "query", "name": "runs", "payload": {"project_id": project, "limit": limit},
    })
