"""Run a verified Codex release with no container egress and one authorized HTTPS call."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import platform
import re
import select
import shutil
import ssl
import stat
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from mandor.codex_source import ReviewError
from mandor.provider_redaction import check_provider_frames

VERSION = "0.180.0"
IMAGE = "python@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254"
_ASSETS = {
    "x86_64": ("codex-x86_64-unknown-linux-musl", 127284127,
               "5e71d014a798f154f0bf569f7b3b580b6506ddc3981fadbe8c7947c9bb8ea008"),
    "aarch64": ("codex-aarch64-unknown-linux-musl", 128786008,
                "4ed8e88d543f90fb5d695303f739f3ec50a515cf1d8cf04f6c24e3d5c9b7409c"),
}
_MAX_SSE = 1_000_000


def native_asset() -> tuple[str, int, str]:
    arch = platform.machine().lower()
    if arch == "arm64":
        arch = "aarch64"
    if arch not in _ASSETS:
        raise ReviewError("unsupported_container_arch")
    return _ASSETS[arch]


def unpack(archive: Path, destination: Path) -> None:
    name, size, expected = native_asset()
    fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src, tempfile.TemporaryFile() as verified:
        meta = os.fstat(src.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_size != size:
            raise ReviewError("unverified_codex_archive")
        digest = hashlib.sha256()
        remaining = size
        while remaining:
            chunk = src.read(min(1 << 20, remaining))
            if not chunk:
                raise ReviewError("unverified_codex_archive")
            remaining -= len(chunk)
            digest.update(chunk)
            verified.write(chunk)
        if digest.hexdigest() != expected:
            raise ReviewError("unverified_codex_archive")
        verified.seek(0)
        with tarfile.open(fileobj=verified, mode="r:gz") as contents:
            files = [m for m in contents if m.isfile() and m.name.removeprefix("./") == name]
            if len(files) != 1 or not 0 < files[0].size < 600_000_000:
                raise ReviewError("unsupported_codex_archive")
            with contents.extractfile(files[0]) as binary, destination.open("xb") as out:
                shutil.copyfileobj(binary, out, 1 << 20)
    destination.chmod(0o555)


def verify_stream(raw: bytes, requested_model: str) -> str:
    """Allow assistant text/reasoning only. Never relay a tool invocation to the CLI."""
    if not 0 < len(raw) <= _MAX_SSE:
        raise ReviewError("invalid_provider_response")
    review = None
    for line in raw.splitlines():
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            continue
        obj = json.loads(data)
        kind = obj.get("type", "")
        if not isinstance(kind, str) or not kind.startswith("response."):
            raise ReviewError("invalid_provider_event")
        permitted = {
            "response.created", "response.in_progress", "response.output_item.added",
            "response.output_item.done", "response.content_part.added", "response.content_part.done",
            "response.output_text.delta", "response.output_text.done", "response.completed",
            "response.reasoning_summary_part.added", "response.reasoning_summary_part.done",
            "response.reasoning_summary_text.delta", "response.reasoning_summary_text.done",
            "response.reasoning_text.delta", "response.reasoning_text.done",
        }
        if kind not in permitted:
            raise ReviewError("unexpected_provider_tool")
        item = obj.get("item")
        if item is not None and item.get("type") not in ("message", "reasoning"):
            raise ReviewError("unexpected_provider_tool")
        if any(x.get("type") not in ("message", "reasoning")
               for x in obj.get("response", {}).get("output", [])):
            raise ReviewError("unexpected_provider_tool")
        if kind == "response.completed":
            response = obj["response"]
            observed_model = response.get("model")
            if not isinstance(observed_model, str) or not re.fullmatch(
                re.escape(requested_model) + r"(?:-[0-9]{4}-[0-9]{2}-[0-9]{2})?", observed_model
            ):
                raise ReviewError("provider_model_mismatch")
            output = response["output"]
            if review is not None or response.get("status") != "completed" or not isinstance(output, list):
                raise ReviewError("invalid_provider_completion")
            if any(x.get("type") not in ("message", "reasoning") for x in output):
                raise ReviewError("unexpected_provider_tool")
            texts = [part["text"] for x in output if x.get("type") == "message"
                     and x.get("role") == "assistant" for part in x["content"]
                     if part.get("type") == "output_text"]
            if len(texts) != 1 or not isinstance(texts[0], str):
                raise ReviewError("no_single_review")
            review = texts[0].strip()
    if not review or len(review.encode()) > 16384:
        raise ReviewError("no_bounded_review")
    return review


def native_request(event: dict, approved_prompt: str, model: str) -> dict:
    """Forward the CLI's actual model, instructions and messages without rewriting them."""
    native = event.get("native")
    if not isinstance(native, dict) or set(native) - {"input", "instructions", "model"}:
        raise ReviewError("invalid_native_request")
    encoded = json.dumps(native, sort_keys=True, separators=(",", ":")).encode()
    if (len(encoded) > 190_000 or hashlib.sha256(encoded).hexdigest() != event.get("native_sha256")
        or native.get("model") != model or not isinstance(native.get("instructions", ""), str)):
        raise ReviewError("invalid_native_request")
    rows = native.get("input")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 32:
        raise ReviewError("invalid_native_input")
    has_approved = False
    for row in rows:
        if (not isinstance(row, dict) or row.get("type", "message") != "message"
            or row.get("role") not in ("developer", "user", "system")
            or not isinstance(row.get("content"), list)):
            raise ReviewError("unsupported_native_context")
        for piece in row["content"]:
            if (not isinstance(piece, dict) or piece.get("type") != "input_text"
                or not isinstance(piece.get("text"), str)):
                raise ReviewError("unsupported_native_context")
            if row["role"] == "user" and approved_prompt in piece["text"]:
                has_approved = True
    if not has_approved:
        raise ReviewError("approved_source_missing")
    # Custody: the CLI can see only its pinned code, base runtime and this one
    # approved input. Preserve native textual context; enforce turn-level policy.
    return {**native, "stream": True, "store": False, "tools": [], "max_output_tokens": 1500}


def request_openai(native: dict, model: str, api_key: str, deadline: float) -> bytes:
    """One fixed Responses request; no redirection, retries, tools or host context."""
    if native.get("model") != model:
        raise ReviewError("model_mismatch")
    body = json.dumps(native).encode()
    if not 0 < len(body) <= 200_000:
        raise ReviewError("request_too_large")
    timeout = min(75, deadline - time.monotonic())
    if timeout <= 0:
        raise ReviewError("deadline")
    conn = http.client.HTTPSConnection("api.openai.com", timeout=timeout, context=ssl.create_default_context())
    try:
        conn.request("POST", "/v1/responses", body=body, headers={
            "Authorization": "Bearer " + api_key, "Content-Type": "application/json",
            "Accept": "text/event-stream",
        })
        sock = conn.sock
        response = conn.getresponse()
        if response.status != 200:
            raise ReviewError("provider_request_not_accepted")
        if response.getheader("Content-Type", "").split(";")[0].lower() != "text/event-stream":
            raise ReviewError("invalid_provider_response")
        data = bytearray()
        while len(data) <= _MAX_SSE:
            if time.monotonic() >= deadline:
                raise ReviewError("deadline")
            if sock is not None and sock.fileno() != -1:
                sock.settimeout(max(0.1, deadline - time.monotonic()))
            chunk = response.read1(min(65536, _MAX_SSE - len(data) + 1))
            if not chunk:
                raw = bytes(data)
                check_provider_frames(raw, api_key)
                return raw
            data.extend(chunk)
        raise ReviewError("provider_output_limit")
    finally:
        conn.close()


def _docker():
    # Use a trusted local installation, never an executable from a checkout.
    for path in ("/usr/bin/docker", "/usr/local/bin/docker", "/opt/homebrew/bin/docker"):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    raise ReviewError("local_docker_required")


def _frame(stream, deadline, *, send=None):
    fd = stream.fileno()
    payload = memoryview(json.dumps(send).encode() + b"\n") if send is not None else None
    data = bytearray()
    while len(data) <= 300_000:
        wait = deadline - time.monotonic()
        if wait <= 0:
            raise ReviewError("deadline")
        if payload is not None:
            if not select.select([], [fd], [], wait)[1]:
                raise ReviewError("deadline")
            payload = payload[os.write(fd, payload[:4096]):]
            if not payload:
                return None
        else:
            if not select.select([fd], [], [], wait)[0]:
                raise ReviewError("deadline")
            chunk = os.read(fd, 4096)
            if not chunk:
                raise ReviewError("isolated_cli_unavailable")
            data.extend(chunk)
            if b"\n" in data:
                return json.loads(data)
    raise ReviewError("cli_output_limit")


def container_review(archive: Path, prompt: str, model: str, call) -> str:
    """No checkout, secrets, Docker socket, network, or writable host mounts in container."""
    with tempfile.TemporaryDirectory(prefix="mandor-codex-") as tmp:
        root = Path(tmp)
        binary = root / "codex"
        unpack(archive, binary)
        shim = Path(__file__).with_name("codex_shim.py").resolve()
        docker = _docker()
        cid = root / "cid"
        for p in (binary, shim):
            if "," in str(p) or not p.is_file():
                raise ReviewError("invalid_runtime_mount")
        env = {"HOME": str(root), "PATH": os.defpath, "DOCKER_CONFIG": str(root / "empty-config")}
        if not Path("/var/run/docker.sock").is_socket():
            local = Path.home() / ".docker/run/docker.sock"
            rootless = Path("/run/user") / str(os.getuid()) / "docker.sock"
            sock = next((p for p in (local, rootless) if p.is_socket()), None)
            if sock is None:
                raise ReviewError("local_docker_required")
            env["DOCKER_HOST"] = f"unix://{sock}"
        args = [
            docker, "run", "--rm", "-i", "--pull=never", "--network=none", "--read-only",
            "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65534:65534",
            "--memory=768m", "--cpus=1", "--pids-limit=64", "--cidfile", str(cid),
            "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=67108864,mode=1777",
            "--mount", f"type=bind,src={binary},dst=/opt/mandor-codex,readonly",
            "--mount", f"type=bind,src={shim},dst=/opt/mandor-bridge.py,readonly",
            "--entrypoint", "/usr/local/bin/python3", IMAGE, "-I", "-S", "-B", "/opt/mandor-bridge.py",
        ]
        proc = subprocess.Popen(args, env=env, cwd="/", stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 115
        try:
            _frame(proc.stdin, deadline, send={"prompt": prompt, "model": model})
            event = _frame(proc.stdout, deadline)
            if event.get("event") != "one_response_request":
                raise ReviewError("cli_did_not_request_review")
            native = native_request(event, prompt, model)
            raw = call(native, model, deadline)
            expected = verify_stream(raw, model)
            _frame(proc.stdin, deadline, send={"sse": base64.b64encode(raw).decode("ascii")})
            event = _frame(proc.stdout, deadline)
            if event.get("event") != "cli_complete" or event.get("review", "").strip() != expected:
                raise ReviewError("cli_review_not_confirmed")
            if proc.wait(timeout=max(1, deadline - time.monotonic())) != 0:
                raise ReviewError("cli_review_not_confirmed")
            return expected
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
            proc.stdin.close()
            proc.stdout.close()
            if cid.is_file():
                actual = cid.read_text("ascii").strip()
                if re.fullmatch("[a-f0-9]{64}", actual):
                    subprocess.run([docker, "rm", "-f", actual], env=env, cwd="/",
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   check=False, timeout=10)
