"""Drive the owner CLI against a real HTTP peer with dummy credentials and a Git fixture."""

import hashlib
import http.client
import json
import subprocess
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from mandor import grok_review
from mandor.cli import main

TEXT = b"def double(count: int) -> int:\n    return count * 2\n"
MODEL = "grok-4.20-0309-reasoning"
TOKEN = "fixture-value-never-billed"


@pytest.fixture
def scope(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    (repo / "calc.py").write_bytes(TEXT)
    (repo / "other.py").write_text("# OTHER_CODE_PRIVATE\n")
    subprocess.run([*git, "add", "calc.py", "other.py"], check=True)
    subprocess.run(
        [
            *git,
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "user.name=Fixture",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    (repo / "calc.py").write_text("# dirty source must never be sent")
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    sha = hashlib.sha256(TEXT).hexdigest()
    common = [
        "--repo",
        str(repo),
        "--revision",
        head,
        "--source",
        "calc.py",
        "--sha256",
        sha,
        "--project",
        "p1",
        "--run-key",
        "r1",
        "--model",
        MODEL,
    ]
    live = ["--state-dir", str(root), "--allow-paid-source-upload", "--confirm-sha256", sha]
    return common, live, root


def response():
    return {
        "object": "response",
        "status": "completed",
        "model": MODEL,
        "store": False,
        "tools": [],
        "tool_choice": "none",
        "output": [
            {"type": "reasoning", "summary": [{"text": "PRIVATE_PROVIDER_INTERNAL"}]},
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "Consider a test for zero."}],
            },
        ],
    }


@contextmanager
def peer(monkeypatch, outcome="ok"):
    calls = []
    monkeypatch.setenv("MANDOR_XAI_API_KEY", TOKEN)
    monkeypatch.setenv("HTTP_PROXY", "http://unused.invalid/")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, self.headers["Authorization"], body))
            if outcome == "lost":
                self.close_connection = True
                return
            if outcome == "slow":
                time.sleep(0.12)
            reply = response()
            if outcome in ("credential", "secret"):
                reply["output"][1]["content"][0]["text"] = (
                    TOKEN if outcome == "credential" else "sk-syntheticSecretValueOnly"
                )
            if outcome == "tool":
                reply["output"].append({"type": "function_call"})
            elif outcome == "wrong_model":
                reply["model"] = "other"
            elif outcome == "partial":
                reply["status"] = "incomplete"
            elif outcome == "stored":
                reply["store"] = True
            elif outcome == "large":
                reply["padding"] = "x" * 70000
            body = json.dumps(reply).encode()
            self.send_response(307 if outcome == "redirect" else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if outcome == "redirect":
                self.send_header("Location", "https://unused.invalid/")
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def local(host, *, timeout):
            assert host == "api.x.ai" and timeout <= 60
            return http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=timeout)

        monkeypatch.setattr(grok_review.http.client, "HTTPSConnection", local)
        try:
            yield calls
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_one_scoped_paid_call_and_private_review(scope, monkeypatch, capsys):
    args, live, root = scope
    with peer(monkeypatch) as calls:
        assert main(["grok-review", "plan", *args]) == 0
        assert json.loads(capsys.readouterr().out)["bytes_to_share"] == len(TEXT)
        assert not calls and not list(root.iterdir())
        assert main(["grok-review", "run", *args, *live]) == 0
        public = capsys.readouterr().out
        receipt = json.loads(public)
        path, auth, body = calls[0]
        assert path == "/v1/responses" and auth == "Bearer " + TOKEN
        assert set(body) == {
            "model",
            "store",
            "stream",
            "tools",
            "tool_choice",
            "max_output_tokens",
            "input",
        }
        assert body["input"] == [
            {"role": "system", "content": grok_review.INSTRUCTION},
            {"role": "user", "content": TEXT.decode()},
        ]
        assert body["tools"] == [] and body["tool_choice"] == "none"
        assert body["max_output_tokens"] == 1800 and body["model"] == MODEL
        assert body["stream"] is body["store"] is False
        assert receipt["state"] == "review_pending"
        assert receipt["publish_authorized"] is receipt["release_authorized"] is False
        run = root / receipt["private_run_directory"]
        disk = json.loads((run / "receipt.json").read_text())
        assert disk["source"] == "owner_grok_xai_responses" and disk["provider"] == "grok"
        assert disk["input_sha256"] == hashlib.sha256(TEXT).hexdigest()
        artifact = (run / "review.txt").read_bytes()
        assert artifact == b"Consider a test for zero."
        assert disk["artifact_sha256"] == hashlib.sha256(artifact).hexdigest()
        assert all(f.stat().st_mode & 0o077 == 0 for f in (run, *run.iterdir()))
        assert not any(
            x in public for x in [TOKEN, "PRIVATE_PROVIDER_INTERNAL", "Consider a test", "double("]
        )
        assert main(["grok-review", "run", *args, *live]) == 2
        assert json.loads(capsys.readouterr().out)["reason"] == "already_reserved_never_retry"
        assert len(calls) == 1


@pytest.mark.parametrize(
    "outcome", ["lost", "redirect", "partial", "wrong_model", "stored", "tool", "large"]
)
def test_unknown_never_reissues_or_executes(scope, monkeypatch, capsys, outcome):
    args, live, root = scope
    with peer(monkeypatch, outcome) as calls:
        assert main(["grok-review", "run", *args, *live]) == 2
        out = json.loads(capsys.readouterr().out)
        assert out["state"] == "unknown" and out["artifact_sha256"] is None
        assert not (root / out["private_run_directory"] / "review.txt").exists()
        assert main(["grok-review", "run", *args, *live]) == 2
        assert len(calls) == 1


@pytest.mark.parametrize(
    "case", ["digest", "revision", "scope", "consent", "public_root", "link", "key", "model"]
)
def test_no_io_stale_or_unapproved(scope, monkeypatch, capsys, case):
    args, live, root = scope
    with peer(monkeypatch) as calls:
        if case == "digest":
            args[args.index("--sha256") + 1] = "f" * 64
        elif case == "revision":
            args[args.index("--revision") + 1] = "0" * 40
        elif case == "scope":
            args[args.index("--source") + 1] = "../other.py"
        elif case == "consent":
            live.remove("--allow-paid-source-upload")
        elif case == "public_root":
            root.chmod(0o755)
        elif case == "link":
            alias = root.parent / "alias"
            alias.symlink_to(root, target_is_directory=True)
            live[live.index("--state-dir") + 1] = str(alias)
        elif case == "key":
            monkeypatch.delenv("MANDOR_XAI_API_KEY")
        else:
            args[args.index("--model") + 1] = "grok-4-multi-agent"
        assert main(["grok-review", "run", *args, *live]) == 2
        assert json.loads(capsys.readouterr().out)["state"] == "denied"
        assert not calls and not list(root.iterdir())


@pytest.mark.parametrize("scenario", ["credential", "secret", "slow"])
def test_strict_deadline_or_secret_rejected_before_artifact(scope, monkeypatch, capsys, scenario):
    args, live, root = scope
    with peer(monkeypatch, scenario) as calls:
        if scenario == "slow":
            monkeypatch.setattr(grok_review, "REQUEST_SECONDS", 0.04)
        assert main(["grok-review", "run", *args, *live]) == 2
        raw = capsys.readouterr().out
        result = json.loads(raw)
        assert result["state"] == "unknown"
        assert result["reason"] == (
            "request_deadline_unknown" if scenario == "slow" else "sensitive_review_rejected"
        )
        private = root / result["private_run_directory"]
        assert not (private / "review.txt").exists()
        for path in private.iterdir():
            assert (
                TOKEN not in path.read_text()
                and "sk-syntheticSecretValueOnly" not in path.read_text()
            )
        assert main(["grok-review", "run", *args, *live]) == 2
        assert len(calls) == 1 and TOKEN not in raw


def test_pinned_registry_grok_and_explicit_native_recovery(scope, monkeypatch, capsys):
    import argparse

    common, flags, root = scope
    prefix = ["plugins", "--db", str(root / "registry.db"), "--project", "p1"]

    def invoke(args, code=0):
        assert main(prefix + args) == code
        captured = capsys.readouterr()
        return json.loads(captured.out) if captured.out else captured.err

    invoke(["install", "grok", "--ref", "mode_ref=policy://operator/consent"])
    invoke(["enable", "grok", "--expected", "1"])
    invoke(["pin", "grok", "--run", "r1"])
    args = dict(zip(common[::2], common[1::2], strict=True))
    cli = ["invoke", "grok", "--run", "r1", "--revision", "2", "--repo", args["--repo"],
           "--commit", args["--revision"], "--source", args["--source"], "--sha256", args["--sha256"],
           "--model", args["--model"], *flags]
    with peer(monkeypatch) as calls:
        no_consent = [x for x in cli if x != "--allow-paid-source-upload"]
        assert "explicit_paid_source_digest_required" in invoke(no_consent, 1) and not calls
        first = invoke(cli)
        assert first["receipt"]["state"] == "review_pending" and first["admission"]["revision"] == 2
        assert invoke(cli)["admission"]["reused"] and len(calls) == 1
        invoke(["disable", "grok", "--expected", "2"])
        assert "not_enabled" in invoke(cli, 1) and len(calls) == 1

    ns = argparse.Namespace(project="p1", run_key="r1", attempt=1, revision=args["--revision"],
                            sha256=args["--sha256"], model=args["--model"], state_dir=root)
    report, rc = grok_review.inspect_saved(ns)
    assert rc == 0 and report == first["receipt"]
    directory = root / report["private_run_directory"]
    ns.attempt = 2
    with pytest.raises(grok_review.GrokFailure, match="reservation_mismatch"):
        grok_review.inspect_saved(ns)
    ns.attempt = 1
    (directory / "review.txt").write_bytes(b"replacement")
    with pytest.raises(grok_review.GrokFailure, match="artifact_drift"):
        grok_review.inspect_saved(ns)


def test_missing_grok_receipt_never_reopens_new_request(scope, monkeypatch, capsys):
    from argparse import Namespace

    common, flags, root = scope
    with peer(monkeypatch) as calls:
        assert main(["grok-review", "run", *common, *flags]) == 0
        initial = json.loads(capsys.readouterr().out)
        path = root / initial["private_run_directory"] / "receipt.json"
        path.unlink()
        params = dict(zip(common[::2], common[1::2], strict=True))
        args = Namespace(revision=params["--revision"], sha256=params["--sha256"], project="p1",
                         model=params["--model"], run_key="r1", attempt=1, state_dir=root)
        result, rc = grok_review.inspect_saved(args)
        assert rc == 2 and result["state"] == "unknown" and result["artifact_sha256"] is None
        assert len(calls) == 1 and not path.exists()
