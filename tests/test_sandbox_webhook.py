"""Production raw webhook paths with controlled data, not an actual provider delivery."""

from __future__ import annotations

import argparse
import hmac
import http.client
import json
import os
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta

import pytest

from mandor.domain.errors import DomainError
from mandor.github.provider import SecretRef
from mandor.sandbox_config import CONFIG, WORKFLOW
from mandor.sandbox_webhook import REFERENCE, SECRET, HookVerifier, existing, receive

CFG = {"schema": CONFIG, "project_id": "first", "owner": "sample", "repo": "sandbox",
       "repository_id": 8, "head_sha": "b" * 40, "branch": "main", "workflow_id": 14}
KEY = b"x" * 48
ID = "12345678-abcd-1234-9876-123456789abc"


def payload(now):
    repo = {"full_name": "sample/sandbox", "id": 8}
    return {"action": "completed", "repository": dict(repo), "workflow": {"id": 14, "path": WORKFLOW},
            "sender": {"login": "must-not-be-retained"},
            "workflow_run": {"id": 33, "run_attempt": 1, "workflow_id": 14, "repository": dict(repo),
                             "head_repository": dict(repo), "head_sha": "b" * 40, "head_branch": "main",
                             "event": "workflow_dispatch", "status": "completed", "conclusion": "success",
                             "updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}}


def package(data):
    raw = json.dumps(data).encode()
    return raw, {"x-github-event": "workflow_run", "x-github-delivery": ID,
                 "x-hub-signature-256": "sha256=" + hmac.digest(KEY, raw, "sha256").hex()}


def ingest(folder, raw, headers, mode="operator_capture", config=None):
    return receive(config or CFG, 33, 1, folder, mode, raw, headers, HookVerifier(KEY))


def test_github_signature_documented_vector():
    v = HookVerifier(b"It's a Secret to Everybody")
    sig = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"
    assert v.verify(b"Hello, World!", sig, REFERENCE)
    assert not v.verify(b"Hello, World!\n", sig, REFERENCE)
    assert not v.verify(b"Hello, World!", sig, SecretRef("other"))


@pytest.mark.parametrize("field", [
    "wrong-repo", "wrong-head", "foreign-fork", "wrong-attempt", "wrong-run",
    "wrong-workflow", "bad-action", "stale", "future", "bad-signature", "duplicate-key",
    "wrong-header", "malformed-delivery", "wrong-path",
])
def test_rejected_before_store(field, tmp_path):
    now = datetime.now(UTC)
    if field == "stale":
        now -= timedelta(hours=1)
    if field == "future":
        now += timedelta(minutes=1)
    doc = payload(now)
    job = doc["workflow_run"]
    if field == "wrong-repo":
        doc["repository"]["id"] = 9
    if field == "foreign-fork":
        job["head_repository"]["full_name"] = "other/sandbox"
    if field == "wrong-head":
        job["head_sha"] = "c" * 40
    if field == "wrong-attempt":
        job["run_attempt"] = True
    if field == "wrong-run":
        job["id"] = 444
    if field == "wrong-workflow":
        doc["workflow"]["id"] = 7
    if field == "wrong-path":
        job["path"] = "other.yml"
    if field == "bad-action":
        doc["action"] = "requested"
    raw, headers = package(doc)
    if field == "wrong-header":
        headers["x-github-event"] = "push"
    if field == "malformed-delivery":
        headers["x-github-delivery"] = "unsafe"
    if field == "bad-signature":
        raw += b" "
    if field == "duplicate-key":
        raw = raw.replace(b'{"action":', b'{"action":"completed","action":', 1)
        headers["x-hub-signature-256"] = "sha256=" + hmac.digest(KEY, raw, "sha256").hex()
    with pytest.raises((ValueError, DomainError)):
        ingest(tmp_path / "store", raw, headers)
    assert not list(tmp_path.iterdir())


def test_durable_dedup_binding_and_no_provenance_upgrade(tmp_path):
    folder = tmp_path / "store"
    doc = payload(datetime.now(UTC))
    raw, h = package(doc)
    first = ingest(folder, raw, h)
    assert first["mode"] == "operator_capture" and not first["duplicate"]
    repeat = ingest(folder, raw, h, "loopback_received")
    assert repeat == {**first, "duplicate": True, "input_mode": "loopback_received"}
    assert existing(CFG, 33, 1, folder) == first
    with pytest.raises(ValueError):
        ingest(folder, raw, {**h, "x-github-delivery": ID.replace("1", "2")})
    with pytest.raises(ValueError):
        ingest(folder, *package({**doc, "extra": True}))
    with pytest.raises(ValueError):
        ingest(folder, raw, h, config={**CFG, "project_id": "neighbor"})
    for path in folder.iterdir():
        assert b"must-not-be-retained" not in path.read_bytes()


def args_for(command, tmp_path, out):
    return ["sandbox", command, "--config", str(tmp_path / "config"), "--run-id", "33",
            "--attempt", "1", "--store-dir", str(tmp_path / "journal"), "--evidence", str(out)]


def test_one_real_loopback_socket_and_capture_on_reopen(tmp_path):
    (tmp_path / "config").write_text(json.dumps(CFG))
    raw, headers = package(payload(datetime.now(UTC)))
    evidence = tmp_path / "first"
    prefix = [sys.executable, "-m", "mandor"]
    env = {**os.environ, SECRET: KEY.decode()}
    with subprocess.Popen(
        prefix + args_for("webhook-listen", tmp_path, evidence)
        + ["--port", "0", "--timeout", "15", "--allow-loopback"],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as child:
        line = child.stdout.readline()
        assert line, child.stderr.read()
        start = json.loads(line)
        assert start["listening"] == "127.0.0.1"
        con = http.client.HTTPConnection("127.0.0.1", start["port"], timeout=5)
        con.request("POST", "/mandor/github/webhook", raw, {**headers, "content-type": "application/json"})
        assert con.getresponse().status == 202
        con.close()
        output, error = child.communicate(timeout=10)
        assert child.returncode == 0 and not error
        assert json.loads(output) == json.loads(evidence.read_text())
        assert json.loads(output)["mode"] == "loopback_received"
    for name, data in [("raw", raw), ("headers", json.dumps(headers).encode())]:
        p = tmp_path / name
        p.write_bytes(data)
        p.chmod(0o600)
    proc = subprocess.run(
        prefix + args_for("webhook-capture", tmp_path, tmp_path / "repeat")
        + ["--headers", str(tmp_path / "headers"), "--body", str(tmp_path / "raw")],
        capture_output=True, text=True, check=False, timeout=5, env=env,
    )
    assert proc.returncode == 0 and json.loads(proc.stdout)["duplicate"]
    assert not json.loads(proc.stdout)["provider_state_verified"]
    assert KEY.decode() not in proc.stdout and "must-not-be-retained" not in proc.stdout


def test_socket_framing_rejects_ambiguous_or_unbounded_inputs():
    from mandor.sandbox_webhook_http import _request

    for line in [b"Transfer-Encoding: chunked", b"Content-Length: 99", b"Host: evil.invalid",
                 b"Expect: 100-continue", b"Content-Encoding: gzip"]:
        left, right = socket.socketpair()
        with left, right:
            left.sendall(b"POST /mandor/github/webhook HTTP/1.1\r\nHost: 127.0.0.1:8765\r\n"
                         b"Content-Type: application/json\r\nContent-Length: 2\r\n" + line
                         + b"\r\n\r\n{}")
            left.shutdown(socket.SHUT_WR)
            with pytest.raises(ValueError):
                _request(right, 8765, time.monotonic() + 1)


def test_bound_reconciliation_requires_independent_get(tmp_path, monkeypatch, capsys):
    from mandor import sandbox_cli
    from mandor.sandbox_webhook_cli import run

    folder = tmp_path / "journal"
    cfg = tmp_path / "config"
    out = tmp_path / "answer"
    cfg.write_text(json.dumps(CFG))
    raw, headers = package(payload(datetime.now(UTC)))
    ingest(folder, raw, headers)
    calls = []

    def get(config, run_id, attempt):
        calls.append((config, run_id, attempt))
        return {"state": "failed", "reason": "run_not_successful", "release_authorized": False}

    monkeypatch.setattr(sandbox_cli, "_observe", get)
    args = argparse.Namespace(sandbox_action="webhook-reconcile", config=cfg, run_id=33, attempt=1,
                              store_dir=folder, evidence=out, allow_network=True)
    assert run(args) == 1 and calls == [(CFG, 33, 1)]
    result = json.loads(capsys.readouterr().out)
    assert result["observation"]["state"] == "failed"  # Even though signed body said success.
    assert result["receipt"]["wake_up_only"] and not result["publish_authorized"]
    args.config = tmp_path / "other"
    args.config.write_text(json.dumps({**CFG, "project_id": "other"}))
    args.evidence = tmp_path / "missing"
    with pytest.raises(ValueError):
        run(args)
    assert len(calls) == 1 and not args.evidence.exists()
