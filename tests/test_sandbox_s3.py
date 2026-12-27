"""Run the real SDK signer and transport against a disposable S3 protocol fixture."""

from __future__ import annotations

import hashlib
import http.client
import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from mandor.artifacts import sandbox_s3 as s3
from mandor.cli import main


@pytest.fixture
def target():
    return s3.S3SandboxTarget("ap-southeast-3", "mandor-sandbox-owner", "123456789012", "demo")


@contextmanager
def peer(monkeypatch, target, scenario="normal"):
    records = []
    saved = {}
    monkeypatch.setenv("MANDOR_S3_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("MANDOR_S3_SECRET_ACCESS_KEY", "fixture-secret")
    monkeypatch.setenv("MANDOR_S3_SESSION_TOKEN", "fixture-session")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def process(self):
            records.append((self.command, self.path))
            assert self.headers["Host"] == target.host
            assert self.headers["x-amz-expected-bucket-owner"] == target.account
            signature = self.headers["Authorization"]
            assert signature.startswith("AWS4-HMAC-SHA256 Credential=testing/")
            assert f"/{target.region}/s3/aws4_request" in signature
            assert "x-amz-expected-bucket-owner" in signature
            assert self.headers["x-amz-security-token"] == "fixture-session"
            assert self.path.startswith(f"/{target.bucket}/mandor-sandbox/{target.project}/sha256/")
            if scenario == "redirect":
                self.send_response(307)
                self.send_header("Location", "https://other.invalid/")
                self.end_headers()
                return
            if self.command == "PUT":
                body = self.rfile.read(int(self.headers["Content-Length"]))
                assert self.headers["If-None-Match"] == "*" and "if-none-match" in signature
                assert self.path.rsplit("/", 1)[1] == hashlib.sha256(body).hexdigest()
                if scenario == "conflict":
                    self.send_response(409)
                elif scenario == "lost_response":
                    saved[self.path] = body
                    self.close_connection = True
                    return
                elif self.path in saved:
                    self.send_response(412)
                else:
                    saved[self.path] = body
                    self.send_response(200)
                self.end_headers()
                return
            if scenario == "read_outage":
                self.send_response(503)
                self.end_headers()
                return
            if self.path not in saved:
                self.send_response(404)
                self.end_headers()
                return
            expected = saved[self.path]
            data = (b"x" * len(expected)) if scenario == "corrupt" else expected
            self.send_response(200)
            self.send_header("Content-Length", str(90000 if scenario == "oversize" else len(data)))
            self.send_header("x-amz-meta-sha256", self.path.rsplit("/", 1)[1])
            self.end_headers()
            if self.command == "GET":
                self.wfile.write(data)

        do_GET = do_HEAD = do_PUT = process

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def local(host, *, timeout):
            assert host == target.host
            return http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=timeout)

        monkeypatch.setattr(s3.http.client, "HTTPSConnection", local)
        try:
            yield records
        finally:
            server.shutdown()
            thread.join(timeout=5)


def argv(target):
    return [
        "--bucket",
        target.bucket,
        "--project",
        target.project,
        "--expected-owner",
        target.account,
        "--region",
        target.region,
    ]


def test_cli_signed_protocol_replay_read_and_no_discovery(monkeypatch, target, capsys):
    flags = argv(target)
    with peer(monkeypatch, target) as calls:
        assert main(["storage-sandbox", "plan", *flags]) == 0
        assert json.loads(capsys.readouterr().out)["state"] == "offline_plan"
        assert main(["storage-sandbox", "put", *flags, "--allow-create"]) == 2
        assert not calls
        capsys.readouterr()
        run = [
            "storage-sandbox",
            "put",
            *flags,
            "--confirm-bucket",
            target.bucket,
            "--allow-create",
        ]
        for _ in range(2):
            assert main(run) == 0
            out = json.loads(capsys.readouterr().out)
            assert out["state"] == "immutable_probe_verified"
            assert not out["publish_authorized"] and not out["release_authorized"]
        assert main(["storage-sandbox", "read", *flags, "--confirm-bucket", target.bucket]) == 0
        out = capsys.readouterr()
        assert "fixture-secret" not in out.out + out.err
        assert all(p == target.path(s3.PROBE_ID) for _, p in calls)
        assert [m for m, _ in calls] == ["PUT", "HEAD", "GET"] * 2 + ["HEAD", "GET"]


@pytest.mark.parametrize(
    ("scenario", "reason", "expected"),
    [
        ("redirect", "put_outcome_unknown", ["PUT"]),
        ("conflict", "put_conflict", ["PUT"]),
        ("corrupt", "invalid_object_bytes", ["PUT", "HEAD", "GET"]),
        ("oversize", "invalid_object_metadata", ["PUT", "HEAD"]),
    ],
)
def test_fail_closed_no_second_launch(monkeypatch, target, scenario, reason, expected):
    with peer(monkeypatch, target, scenario) as calls:
        store = s3.SandboxS3(target, allow_create=True)
        with pytest.raises(s3.StorageFailure, match=reason):
            store.put(b"benign disposable data")
        assert [m for m, _ in calls] == expected


def test_local_cas_and_sandbox_digest(monkeypatch, target, tmp_path):
    from mandor.object_storage import LocalObjectStorage

    content = b"same bounded object"
    local = LocalObjectStorage(tmp_path / "objects")
    addr = local.put(target.project, content)
    with peer(monkeypatch, target):
        remote = s3.SandboxS3(target, allow_create=True)
        assert remote.put(content) == addr.digest
        assert remote.get(addr.digest) == local.get(target.project, addr.digest)


def test_input_guards_without_io(monkeypatch, target):
    for name in ("ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "SESSION_TOKEN"):
        monkeypatch.delenv("MANDOR_S3_" + name, raising=False)
    monkeypatch.setenv("AWS_PROFILE", "must-not-load")
    store = s3.SandboxS3(target)
    for value in ("../x", "s3://other", "0" * 63):
        with pytest.raises(s3.StorageFailure, match="invalid_digest"):
            store.get(value)
    with pytest.raises(s3.StorageFailure, match="temporary_credentials_required"):
        store.get(s3.PROBE_ID)
    with pytest.raises(s3.StorageFailure, match="write_not_authorized"):
        store.put(s3.PROBE)
    with pytest.raises(s3.StorageFailure, match="invalid_size"):
        s3.SandboxS3(target, allow_create=True).put(b"a" * 65537)
    for loc in ("http://localhost:9999/x", "ap-southeast-3.amazonaws.com/evil"):
        with pytest.raises(s3.StorageFailure, match="invalid_target"):
            s3.S3SandboxTarget(loc, target.bucket, target.account, target.project)
    for bucket in ("production-data", "mandor-sandbox-a/b", "mandor-sandbox-foo.example.com"):
        with pytest.raises(s3.StorageFailure, match="invalid_target"):
            s3.S3SandboxTarget(target.region, bucket, target.account, target.project)


def test_owner_private_input_and_digest_read(target, tmp_path, monkeypatch, capsys):
    obj = tmp_path / "approved.txt"
    obj.write_bytes(b"untrusted private code review with no authority")
    obj.chmod(0o600)
    digest = hashlib.sha256(obj.read_bytes()).hexdigest()
    bind = argv(target)
    upload = ["--input", str(obj), "--sha256", digest]
    net = ["--confirm-bucket", target.bucket]
    prefix = ["storage-sandbox"]
    with peer(monkeypatch, target) as calls:
        assert main(prefix + ["plan", *bind, *upload]) == 0
        assert json.loads(capsys.readouterr().out)["sha256"] == digest
        assert main(prefix + ["put", *bind, *upload, *net, "--allow-create"]) == 2
        assert calls == []
        capsys.readouterr()
        assert (
            main(
                prefix + ["put", *bind, *upload, *net, "--allow-create", "--allow-artifact-upload"]
            )
            == 0
        )
        assert json.loads(capsys.readouterr().out)["state"] == "immutable_artifact_verified"
        assert main(prefix + ["read", *bind, *net, "--sha256", digest]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["size"] == obj.stat().st_size and out["state"] == "existing_artifact_verified"
        assert [m for m, _ in calls] == ["PUT", "HEAD", "GET", "HEAD", "GET"]
        assert all(p == target.path(digest) for _, p in calls)


@pytest.mark.parametrize("kind", ["link", "ancestor", "hardlink", "big", "public", "changed"])
def test_private_input_rejected_before_network(kind, target, tmp_path, monkeypatch):
    import os

    obj = tmp_path / "result"
    obj.write_bytes(b"review")
    obj.chmod(0o600)
    digest = hashlib.sha256(obj.read_bytes()).hexdigest()
    path = obj
    if kind == "link":
        path = tmp_path / "link"
        path.symlink_to(obj)
    elif kind == "ancestor":
        link = tmp_path / "linked"
        link.symlink_to(tmp_path, target_is_directory=True)
        path = link / "result"
    elif kind == "hardlink":
        os.link(obj, tmp_path / "alias")
    elif kind == "big":
        obj.write_bytes(b"x" * 65537)
    elif kind == "public":
        obj.chmod(0o644)
    else:
        obj.write_bytes(b"drift")
    with peer(monkeypatch, target) as calls:
        assert (
            main(
                [
                    "storage-sandbox",
                    "put",
                    *argv(target),
                    "--input",
                    str(path),
                    "--sha256",
                    digest,
                    "--confirm-bucket",
                    target.bucket,
                    "--allow-create",
                    "--allow-artifact-upload",
                ]
            )
            == 2
        )
        assert not calls


@pytest.mark.parametrize(
    ("scenario", "state", "reason"),
    [
        ("lost_response", "unknown", "put_outcome_unknown"),
        ("read_outage", "created_unverified", "read_unavailable"),
        ("corrupt", "created_unverified", "invalid_object_bytes"),
    ],
)
def test_uncertain_write_requires_read_not_retry(
    monkeypatch, target, capsys, scenario, state, reason
):
    with peer(monkeypatch, target, scenario) as calls:
        assert (
            main(
                [
                    "storage-sandbox",
                    "put",
                    *argv(target),
                    "--confirm-bucket",
                    target.bucket,
                    "--allow-create",
                ]
            )
            == 2
        )
        out = json.loads(capsys.readouterr().out)
        assert out == {
            "state": state,
            "reason": reason,
            "next": "read_same_digest_before_any_new_put",
            "sha256": s3.PROBE_ID,
            "release_authorized": False,
            "publish_authorized": False,
        }
        assert [m for m, _ in calls].count("PUT") == 1
        if scenario == "lost_response":
            assert (
                main(
                    [
                        "storage-sandbox",
                        "read",
                        *argv(target),
                        "--confirm-bucket",
                        target.bucket,
                        "--sha256",
                        s3.PROBE_ID,
                    ]
                )
                == 0
            )
