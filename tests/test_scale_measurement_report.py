import json
import subprocess
import sys


def test_scale_measurement_command_is_local_only(tmp_path):
    windows = tmp_path / "windows.json"
    windows.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "previous": {
                    "series": "test",
                    "ordinal": 1,
                    "operations": 1000,
                    "busy_errors": 0,
                    "p95_us": 100,
                    "p99_us": 500,
                    "duplicate_mutation": False,
                    "unresolved_unknown": False,
                    "unbounded_wal": False,
                    "failed_checkpoint": False,
                },
                "current": {
                    "series": "test",
                    "ordinal": 2,
                    "operations": 1000,
                    "busy_errors": 0,
                    "p95_us": 100,
                    "p99_us": 500,
                    "duplicate_mutation": False,
                    "unresolved_unknown": False,
                    "unbounded_wal": False,
                    "failed_checkpoint": False,
                },
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "tools/scale_measurement_report.py",
            "--commit-sha",
            "a" * 40,
            "--run-id",
            "12",
            "--run-attempt",
            "1",
            "--windows",
            str(windows),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert output["not_staging_evidence"] is True
    assert output["scale_decision"]["decision"] == "continue_sqlite"
    assert output["scale_decision"]["release_authorized"] is False
