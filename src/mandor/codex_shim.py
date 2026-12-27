"""Container-only bridge for an isolated Codex CLI with no external network."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def frame(value):
    sys.stdout.write(json.dumps(value, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main():
    config = json.loads(sys.stdin.buffer.readline(100_000))
    prompt, model = config["prompt"], config["model"]
    used = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):  # noqa: N802
            if self.path != "/v1/responses" or used.is_set():
                self.send_error(403)
                return
            size = self.headers.get("Content-Length", "")
            if not size.isdigit() or not 0 < int(size) <= 512_000:
                self.send_error(400)
                return
            raw = self.rfile.read(int(size))
            try:
                req = json.loads(raw)
                has_input = any(
                    isinstance(row, dict) and row.get("role") == "user"
                    and isinstance(row.get("content"), list)
                    and any(isinstance(p, dict) and prompt in str(p.get("text", ""))
                            for p in row["content"])
                    for row in req["input"]
                )
                if req.get("model") != model or req.get("stream") is not True or not has_input:
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                self.send_error(400)
                return
            used.set()
            # Commit to the native CLI semantics as received, not a host-built prompt.
            native = {k: req[k] for k in ("instructions", "input", "model") if k in req}
            encoded = json.dumps(native, sort_keys=True, separators=(",", ":")).encode()
            frame({"event": "one_response_request", "native": native,
                   "native_sha256": hashlib.sha256(encoded).hexdigest()})
            reply = json.loads(sys.stdin.buffer.readline(1_550_000))
            data = base64.b64decode(reply["sse"], validate=True)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with tempfile.TemporaryDirectory(dir="/tmp") as folder, HTTPServer(("127.0.0.1", 0), Handler) as server:
        root = Path(folder)
        for directory in ("home", "codex", "work"):
            (root / directory).mkdir(mode=0o700)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/v1"
        argv = [
            "/opt/mandor-codex", "-a", "never", "exec", "--ignore-user-config",
            "--ignore-rules", "--ephemeral", "--sandbox", "read-only", "--skip-git-repo-check",
            "-m", model, "-c", 'model_provider="mandor"',
            "-c", 'model_providers.mandor.name="Mandor single response"',
            "-c", f'model_providers.mandor.base_url="{url}"',
            "-c", 'model_providers.mandor.wire_api="responses"',
            "-c", 'model_providers.mandor.env_key="MANDOR_BRIDGE_ID"',
            "-c", "model_providers.mandor.supports_websockets=false",
            "-c", "model_providers.mandor.request_max_retries=0",
            "-c", "model_providers.mandor.stream_max_retries=0",
            "-c", 'web_search="disabled"', "-c", "project_doc_max_bytes=0",
            "--disable", "shell_tool", "--disable", "unified_exec", "--disable", "plugins",
            "--disable", "apps", "--disable", "multi_agent", "--disable", "hooks",
            "--output-last-message", str(root / "answer"), "-",
        ]
        proc = subprocess.run(
            argv, input=prompt.encode(), env={"HOME": str(root / "home"), "PATH": "/usr/bin:/bin",
            "CODEX_HOME": str(root / "codex"), "MANDOR_BRIDGE_ID": "local-bridge-only"},
            cwd=root / "work", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=100, check=False,
        )
        server.shutdown()
        answer = root / "answer"
        if not used.is_set() or proc.returncode != 0 or not answer.is_file() or answer.stat().st_size > 16384:
            frame({"event": "cli_failed"})
            return 1
        frame({"event": "cli_complete", "review": answer.read_text("utf-8")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
