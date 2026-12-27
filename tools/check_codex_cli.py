"""No-account interoperability check with the actual pinned Codex CLI inside Docker."""

import hashlib
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout
from importlib.metadata import distribution
from pathlib import Path
from unittest.mock import patch


def fixture_response(native, model, deadline):
    assert "def sample" in json.dumps(native["input"])
    assert isinstance(native["input"], list) and len(native["input"]) > 0
    # Native 0.180.0 can place instructions in developer input and omit the optional root key.
    assert isinstance(native.get("instructions", ""), str) and native["model"] == model
    assert native["tools"] == [] and native["store"] is False
    assert model == "gpt-5.4" and deadline > 0
    answer = "The sample returns x plus one."
    msg = {
        "type": "message", "id": "msg_mandor", "role": "assistant", "status": "completed",
        "content": [{"type": "output_text", "text": answer, "annotations": []}],
    }
    response = {
        "id": "resp_mandor", "object": "response", "created_at": 1, "model": model,
        "status": "completed", "output": [msg], "usage": {
            "input_tokens": 20, "output_tokens": 8, "total_tokens": 28,
        },
    }
    frames = [
        {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
        {"type": "response.output_item.added", "output_index": 0,
         "item": {**msg, "status": "in_progress", "content": []}},
        {"type": "response.content_part.added", "item_id": msg["id"], "output_index": 0,
         "content_index": 0, "part": {**msg["content"][0], "text": ""}},
        {"type": "response.output_text.delta", "item_id": msg["id"], "output_index": 0,
         "content_index": 0, "delta": answer},
        {"type": "response.output_text.done", "item_id": msg["id"], "output_index": 0,
         "content_index": 0, "text": answer},
        {"type": "response.content_part.done", "item_id": msg["id"], "output_index": 0,
         "content_index": 0, "part": msg["content"][0]},
        {"type": "response.output_item.done", "output_index": 0, "item": msg},
        {"type": "response.completed", "response": response},
    ]
    return b"".join(
        f"event: {f['type']}\ndata: {json.dumps({**f, 'sequence_number': i})}\n\n".encode()
        for i, f in enumerate(frames)
    )


class ControlledHTTPS:
    calls = 0
    sock = None

    def __init__(self, host, *, timeout, context):
        assert host == "api.openai.com" and timeout <= 75 and context.check_hostname

    def request(self, method, path, *, body, headers):
        assert method == "POST" and path == "/v1/responses"
        assert headers["Authorization"] == "Bearer controlled-ci-value"
        native = json.loads(body)
        assert native["max_output_tokens"] == 1500
        type(self).calls += 1
        self.body = io.BytesIO(fixture_response(native, native["model"], 1))

    def getresponse(self):
        return self

    status = 200

    def getheader(self, name, default):
        return "text/event-stream" if name == "Content-Type" else default

    def read1(self, size):
        return self.body.read(size)

    def close(self):
        pass


def invoke(entry, cli):
    out = io.StringIO()
    with redirect_stdout(out):
        code = entry(cli)
    assert code == 0
    return json.loads(out.getvalue())


if __name__ == "__main__":
    repo, revision, archive = Path.cwd(), sys.argv[1], Path(sys.argv[2])
    name = "examples/codex/sample.py"
    pin = hashlib.sha256((repo / name).read_bytes()).hexdigest()
    package = distribution("mandor")
    entry = next(ep for ep in package.entry_points if ep.group == "console_scripts" and ep.name == "mandor").load()
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        common = ["--checkout", str(repo), "--commit", revision, "--file", name,
                  "--sha256", pin, "--model", "gpt-5.4", "--project", "ci", "--run-key", "fixture"]
        state = ["--state-dir", str(root / "state")]
        cli = ["codex", "run", *common, *state, "--archive", str(archive),
               "--share-file", "--allow-provider", "--accept-cost"]
        with patch.dict(os.environ, {"MANDOR_CODEX_API_KEY": "controlled-ci-value"}), patch(
            "mandor.codex_runtime.http.client.HTTPSConnection", ControlledHTTPS
        ):
            assert invoke(entry, ["codex", "plan", *common])["max_requests"] == 1
            result = invoke(entry, cli)
            assert result["state"] == "review_pending" and not result["publish_authorized"]
            assert invoke(entry, cli)["replayed"] and ControlledHTTPS.calls == 1
            export = root / "private.txt"
            saved = invoke(entry, ["codex", "receipt", "--project", "ci", "--run-key", "fixture",
                                   *state, "--output", str(export)])
            assert saved["artifact_sha256"] == hashlib.sha256(export.read_bytes()).hexdigest()
            assert export.read_text() == "The sample returns x plus one."
            registry = ["plugins", "--db", str(root / "plugins.db"), "--project", "ci"]
            assert not invoke(entry, [*registry, "install", "codex-cli", "--ref",
                                      "mode_ref=policy://operator/consent"])["enabled"]
            invoke(entry, [*registry, "enable", "codex-cli", "--expected", "1"])
            invoke(entry, [*registry, "pin", "codex-cli", "--run", "plugin-run"])
            rc = [*registry, "invoke", "codex-cli", "--run", "plugin-run", "--revision", "2",
                  "--checkout", str(repo), "--commit", revision, "--file", name, "--sha256", pin,
                  "--model", "gpt-5.4", *state, "--archive", str(archive),
                  "--share-file", "--allow-provider", "--accept-cost"]
            plugin = invoke(entry, rc)
            assert plugin["admission"]["revision"] == 2 and plugin["receipt"]["state"] == "review_pending"
            assert plugin["receipt"]["input_sha256"] == pin and not plugin["admission"]["reused"]
            assert invoke(entry, rc)["receipt"]["replayed"] and ControlledHTTPS.calls == 2
            received = root / "plugin.txt"
            receipt = invoke(entry, ["codex", "receipt", "--project", "ci", "--run-key", "plugin-run",
                                     *state, "--output", str(received)])
            assert receipt["artifact_sha256"] == hashlib.sha256(received.read_bytes()).hexdigest()
            assert received.read_bytes() == export.read_bytes()
    print("Installed Mandor + official Codex 0.180.0 + real isolated OS process; controlled HTTPS; NOT LIVE.")
