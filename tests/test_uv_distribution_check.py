import base64
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
from zipfile import ZipFile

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
    assert env["GIT_CONFIG_NOSYSTEM"] == "1" and env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert Path(env["XDG_CONFIG_HOME"]).is_relative_to(tmp_path)
    assert (Path(env["XDG_CONFIG_DIRS"]) / "uv" / "uv.toml").read_bytes() == b""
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

def test_dependency_proxy_is_not_shared_with_application(harness, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://build-proxy.example:8080")
    base = {"PATH": os.defpath}
    assert harness.dependency_env(base)["HTTPS_PROXY"] == "http://build-proxy.example:8080"
    assert "HTTPS_PROXY" not in base
    monkeypatch.setenv("HTTPS_PROXY", "http://ci:credential@build-proxy.example")
    with pytest.raises(ValueError, match="credential-free"):
        harness.dependency_env(base)


@pytest.mark.parametrize("change", ["none", "digest", "size", "missing", "duplicate", "extra", "self_hash"])
def test_record_must_match_the_exact_wheel_inventory(harness, change):
    verify = importlib.import_module("verify_python_distribution").verify_record
    record = "mandor-0.1.0.dist-info/RECORD"
    name, payload = "mandor/__init__.py", b"package"
    digest = base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).rstrip(b"=").decode()
    row = f"{name},sha256={digest},{len(payload)}"
    rows = [row, f"{record},,"]
    if change == "digest":
        rows[0] = row.replace(digest, "wrong")
    if change == "size":
        rows[0] = row[:-1] + "0"
    if change == "missing":
        rows = rows[1:]
    if change == "duplicate":
        rows.append(row)
    if change == "extra":
        rows.append("unowned.py,,")
    if change == "self_hash":
        rows[1] = f"{record},sha256={digest},0"
    memory = io.BytesIO()
    with ZipFile(memory, "w") as output:
        output.writestr(name, payload)
        output.writestr(record, "\n".join(rows) + "\n")
    with ZipFile(memory) as archive:
        if change == "none":
            verify(archive, record)
        else:
            with pytest.raises(ValueError, match="RECORD"):
                verify(archive, record)
