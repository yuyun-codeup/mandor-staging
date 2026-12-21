import json
import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "tools/dashboard_backlog_fixture.py"
FIXTURE = ROOT / "ui/dashboard/reui-preview/src/dispatch-backlog.v1.json"


def test_fixture_matches_scoped_dispatch_jobs_query():
    fixture = runpy.run_path(str(GENERATOR))["build_fixture"]()
    assert fixture == json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert fixture == {
        "schema_version": 1,
        "healthy": {"pending": 1, "retry": 0, "unknown": 0},
        "incident": {"pending": 1, "retry": 1, "unknown": 1},
    }


@pytest.mark.parametrize("case", ["denied", "wrong_scope", "wrong_kind", "truncated"])
def test_unavailable_or_incomplete_job_query_does_not_yield_counts(case):
    module = runpy.run_path(str(GENERATOR))
    project = module["PROJECT"]
    limit = module["MAX_JOBS"] + 1
    row = {
        "kind": "audit" if case == "wrong_kind" else "job",
        "project_id": "other" if case == "wrong_scope" else project,
        "values": {"kind": "dispatch", "state": "pending"},
    }
    transport = Mock()
    transport.handle.return_value = (
        {"ok": False} if case == "denied" else
        {"ok": True, "data": {"items": [row] * (limit if case == "truncated" else 1)}}
    )
    with pytest.raises(ValueError):
        module["read_backlog"](transport)
    transport.handle.assert_called_once_with({
        "kind": "query", "name": "jobs", "payload": {"project_id": project, "limit": limit},
    })
