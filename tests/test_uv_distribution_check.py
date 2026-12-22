import importlib
import json
import os
from pathlib import Path

import pytest


@pytest.fixture
def harness(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    return importlib.import_module("check_uv_distribution")


def test_private_environment_does_not_inherit_credentials_or_source(harness, tmp_path, monkeypatch):
    for key in ["GITHUB_TOKEN", "PYTHONPATH", "VIRTUAL_ENV", "UV_INDEX", "MANDOR_STAGING"]:
        monkeypatch.setenv(key, "do-not-inherit")
    env = harness.isolated_env(tmp_path)
    assert not set(env) & {"GITHUB_TOKEN", "PYTHONPATH", "VIRTUAL_ENV", "UV_INDEX", "MANDOR_STAGING"}
    assert env["PATH"] == os.defpath
    assert Path(env["UV_CACHE_DIR"]).parent == Path(env["UV_TOOL_DIR"]).parent == tmp_path


@pytest.mark.parametrize("key,value", [
    ("release_decision", "GO"), ("publish_authorized", 0), ("rollback_audit_records", True),
    ("prior_run_pin_preserved", False), ("evidence", "staging"),
])
def test_smoke_rejects_false_success_or_wrong_json_types(harness, key, value):
    witness = {
        "evidence": "synthetic-only", "release_decision": "HOLD", "publish_authorized": False,
        "rollback_persisted": True, "rollback_audit_records": 1, "prior_run_pin_preserved": True,
    }
    harness.check_smoke(json.dumps(witness))
    witness[key] = value
    with pytest.raises(ValueError, match=key):
        harness.check_smoke(json.dumps(witness))
