"""Contract tests: approved blob, native turn controls, receipt custody and retries."""

import hashlib
import json
import sqlite3
import subprocess
from argparse import Namespace
from contextlib import closing
from pathlib import Path

import pytest

from mandor import codex_cli, codex_runtime
from mandor.codex_source import ReviewError, git_blob


@pytest.fixture
def source(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["/usr/bin/git", "-C", str(repo), *args]).strip().decode()

    git("init", "-q")
    path = repo / "sample.py"
    data = b"def increment(x):\n    return x + 1\n"
    path.write_bytes(data)
    (repo / "link.py").symlink_to(path.name)
    git("add", "sample.py", "link.py")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "test")
    return repo, git("rev-parse", "HEAD"), data


def test_only_immutable_blob_can_be_authorized(source):
    repo, commit, data = source
    sha = hashlib.sha256(data).hexdigest()
    (repo / "sample.py").write_text("modified worktree is not consented")
    assert git_blob(repo, commit, "sample.py", sha) == data
    for rev, path, expected in [
        ("0"*40, "sample.py", sha), (commit, "sample.py", "0"*64),
        (commit, "link.py", sha), (commit, "../sample.py", sha), (commit, ".env", sha),
    ]:
        with pytest.raises(ReviewError):
            git_blob(repo, rev, path, expected)


def test_native_input_and_instructions_preserved_but_host_forbids_tools():
    prompt = "Approved short source"
    model = "gpt-5.4"
    native = {"model": model, "instructions": "Native Codex instructions", "input": [
        {"role": "developer", "content": [{"type": "input_text", "text": "Native developer context"}]},
        {"role": "user", "content": [{"type": "input_text", "text": prompt}]},
    ]}
    digest = hashlib.sha256(json.dumps(native, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    frame = {"native": native, "native_sha256": digest}
    out = codex_runtime.native_request(frame, prompt, model)
    assert {k: out[k] for k in native} == native
    assert out["tools"] == [] and out["store"] is False and out["max_output_tokens"] == 1500
    with pytest.raises(ReviewError):
        codex_runtime.native_request(frame, "unapproved file", model)
    frame["native_sha256"] = "f" * 64
    with pytest.raises(ReviewError):
        codex_runtime.native_request(frame, prompt, model)


@pytest.mark.parametrize("kind", ["response.function_call_arguments.done", "response.future_tool",
                                  "response.output_item.added"])
def test_tool_frames_never_reach_cli(kind):
    event = {"type": kind, "item": {"type": "function_call", "name": "unexpected"}}
    with pytest.raises(ReviewError):
        codex_runtime.verify_stream(b"data: " + json.dumps(event).encode() + b"\n\n", "gpt-5.4")


@pytest.fixture
def config(source, tmp_path):
    repo, commit, data = source
    return Namespace(project="review", run_key="r1", checkout=repo, commit=commit,
                     file="sample.py", sha256=hashlib.sha256(data).hexdigest(), model="gpt-5.4",
                     archive=Path("unused.tar.gz"), state_dir=tmp_path / "state",
                     allow_provider=True, share_file=True, accept_cost=True)


def test_durable_private_review_no_real_provider(config, monkeypatch, tmp_path):
    monkeypatch.setenv("MANDOR_CODEX_API_KEY", "offline-fixture-not-a-key")
    content, plan = codex_cli._plan(config)
    assert plan["max_requests"] == 1 and plan["shared_utf8_bytes"] == len(content)
    calls = []

    def transport(native, model, token, deadline):
        assert token == "offline-fixture-not-a-key"
        calls.append(model)
        return b"test transcript"

    def controlled(archive, prompt, model, one):
        assert content.decode() in prompt
        assert one({"model": model}, model, 100) == b"test transcript"
        return "The function returns the next integer. Test a negative input."

    receipt = codex_cli._live(config, content, execute=controlled, request=transport)
    assert receipt["state"] == "review_pending" and receipt["publish_authorized"] is False
    assert receipt["release_authorized"] is False and receipt["input_sha256"] == config.sha256
    assert calls == ["gpt-5.4"]
    assert codex_cli._live(config, content, execute=controlled, request=transport)["replayed"]
    assert calls == ["gpt-5.4"]
    config.output = tmp_path / "human-review.txt"
    assert codex_cli._emit_receipt(config)["artifact_sha256"] == receipt["artifact_sha256"]
    assert hashlib.sha256(config.output.read_bytes()).hexdigest() == receipt["artifact_sha256"]
    with pytest.raises(FileExistsError):
        codex_cli._emit_receipt(config)
    config.output = None
    with closing(sqlite3.connect(config.state_dir / "codex.sqlite")) as conn, conn:
        conn.execute("UPDATE reviews SET review=x'00'")
    with pytest.raises(ReviewError, match="invalid_stored_receipt"):
        codex_cli._emit_receipt(config)


def test_timeout_or_cancel_after_send_never_retries(config, monkeypatch):
    monkeypatch.setenv("MANDOR_CODEX_API_KEY", "offline-fixture-not-a-key")
    content, _ = codex_cli._plan(config)
    calls = []

    def interrupted(native, model, token, deadline):
        calls.append(1)
        raise KeyboardInterrupt

    def controlled(archive, prompt, model, one):
        return one({}, model, 100)

    with pytest.raises(KeyboardInterrupt):
        codex_cli._live(config, content, execute=controlled, request=interrupted)
    replay = codex_cli._live(config, content, execute=controlled, request=interrupted)
    assert replay["state"] == "unknown" and replay["replayed"] and calls == [1]


@pytest.mark.parametrize("flag", ["share_file", "allow_provider", "accept_cost"])
def test_consent_before_state_or_key(config, flag):
    setattr(config, flag, False)
    with pytest.raises(ReviewError, match="all_three_consents_required"):
        codex_cli._live(config, b"")
    assert not config.state_dir.exists()


@pytest.mark.parametrize("observed", ["gpt-5.4", "gpt-5.4-2026-06-01", "gpt-other", None])
def test_provider_response_model_binding(observed):
    event = {
        "type": "response.completed", "response": {"status": "completed", "model": observed,
        "output": [{"type": "message", "role": "assistant",
                    "content": [{"type": "output_text", "text": "private review"}]}]},
    }
    raw = b"data: " + json.dumps(event).encode() + b"\n\n"
    if observed is not None and observed.startswith("gpt-5.4"):
        assert codex_runtime.verify_stream(raw, "gpt-5.4") == "private review"
    else:
        with pytest.raises(ReviewError, match="provider_model_mismatch"):
            codex_runtime.verify_stream(raw, "gpt-5.4")


@pytest.mark.parametrize("kind", ["host", "credential_marker"])
def test_sensitive_review_is_never_persisted_or_retried(config, monkeypatch, kind, tmp_path, capsys):
    key = "dummy-test-sentinel-not-a-credential"
    secret = key if kind == "host" else "ghp_" + "x" * 20
    monkeypatch.setenv("MANDOR_CODEX_API_KEY", key)
    content, _ = codex_cli._plan(config)
    calls = []

    def execute(archive, prompt, model, one):
        one({}, model, 100)
        return "Untrusted answer " + secret

    def controlled(*_args):
        calls.append(1)
        return b"controlled"

    with pytest.raises(ReviewError, match="^sensitive_provider_output$"):
        codex_cli._live(config, content, execute=execute, request=controlled)
    report = codex_cli._live(config, content, execute=execute, request=controlled)
    assert calls == [1] and report["state"] == "unknown" and report["artifact_sha256"] is None
    config.output = tmp_path / "review.txt"
    with pytest.raises(ReviewError, match="review_not_available"):
        codex_cli._emit_receipt(config)
    assert not config.output.exists()
    assert secret.encode() not in (config.state_dir / "codex.sqlite").read_bytes()
    assert secret not in str(capsys.readouterr())


@pytest.mark.parametrize("case", ["encoded_nested_field", "split_deltas", "other_authorization_field"])
def test_sensitive_wire_data_is_denied_before_isolated_cli(case):
    from mandor.provider_redaction import check_provider_frames

    key = "dummy-test-sentinel-not-a-credential"
    if case == "encoded_nested_field":
        raw = b'data: {"extra":{"value":"' + b"".join(
            (chr(92) + f"u{ord(ch):04x}").encode() for ch in key
        ) + b'"}}\n\n'
    elif case == "split_deltas":
        raw = b"".join(b"data: " + json.dumps({"delta": part}).encode() + b"\n\n"
                       for part in (key[:10], key[10:]))
    else:
        raw = b'data: {"response":{"extra":"Bearer aaaaaaaaabbbbbbbbb"}}\n\n'
    with pytest.raises(ReviewError, match="^sensitive_provider_output$"):
        check_provider_frames(raw, key)


@pytest.mark.parametrize("echo", [True, False])
def test_real_http_reader_checks_before_returning_response_bytes(monkeypatch, echo):
    import io
    import time

    key = "dummy-unaligned-secret-for-test"
    text = key if echo else "A normal code review"
    body = b"data: " + json.dumps({"delta": text}).encode() + b"\n\n"

    class Transport:
        sock = None
        status = 200

        def __init__(self, host, *, timeout, context):
            assert host == "api.openai.com" and context.check_hostname and 0 < timeout <= 75
            self.stream = io.BytesIO(body)

        def request(self, method, path, *, body, headers):
            assert method == "POST" and path == "/v1/responses"
            assert headers["Authorization"] == "Bearer " + key

        def getresponse(self):
            return self

        def getheader(self, header, default):
            assert header == "Content-Type"
            return "text/event-stream"

        def read1(self, size):
            return self.stream.read(min(5, size))

        def close(self):
            pass

    monkeypatch.setattr(codex_runtime.http.client, "HTTPSConnection", Transport)
    args = ({"model": "gpt-5.4"}, "gpt-5.4", key, time.monotonic() + 10)
    if echo:
        with pytest.raises(ReviewError, match="^sensitive_provider_output$"):
            codex_runtime.request_openai(*args)
    else:
        assert codex_runtime.request_openai(*args) == body
