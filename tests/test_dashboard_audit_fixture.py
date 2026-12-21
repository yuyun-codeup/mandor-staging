import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "ui/dashboard/reui-preview/src/audit-fixture.v1.json"


def test_preview_fixture_matches_canonical_project_audit_projection():
    process = subprocess.run(
        [sys.executable, str(ROOT / "tools/dashboard_audit_fixture.py")],
        check=True, capture_output=True, text=True, timeout=15,
    )
    data = json.loads(process.stdout)
    assert data == json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert [row["audit_id"] for row in data["items"]] == [
        "audit_001", "audit_002", "audit_003", "audit_004",
    ]
    assert all(set(row) == {"audit_id", "action", "occurred_at"} for row in data["items"])
