"""Offline acceptance of the installed sandbox CLI, at the HTTPS wire boundary."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import stat
import sys
import tempfile
from importlib import metadata
from pathlib import Path
from unittest.mock import patch

OWNER = "sample-org"
REPO = "sandbox"
SHA = "a" * 40
TOKEN = "ghs_testonly204notacredential"
RUN = 17
WORKFLOW = ".github/workflows/mandor-sandbox-acceptance.yml"
CONFIG = {
    "schema": "mandor.sandbox.config.v1",
    "project_id": "preview-local",
    "owner": OWNER,
    "repo": REPO,
    "repository_id": 123,
    "head_sha": SHA,
    "branch": "main",
    "workflow_id": 42,
}
EXPECTED = {
    "schema": "mandor.sandbox.observation.v1", "source": "github-actions",
    "project_id": "preview-local", "owner": OWNER, "repo": REPO, "repository_id": 123,
    "head_sha": SHA, "branch": "main", "workflow_id": 42, "workflow_path": WORKFLOW,
    "run_id": RUN, "run_attempt": 1, "state": "succeeded", "reason": "acceptance_job_passed",
    "publish_authorized": False, "release_authorized": False,
}


class Response(io.BytesIO):
    status = 200

    def getheader(self, name, default=None):
        if name.lower() == "content-type":
            return "application/json"
        return default


def wire(scenario, seen):
    """Replace I/O only. All routing, target checks, status and output are production code."""
    prefix = f"/repos/{OWNER}/{REPO}"
    run_path = f"{prefix}/actions/runs/{RUN}"
    calls = [prefix, f"{prefix}/git/commits/{SHA}", run_path,
             f"{run_path}/attempts/1/jobs?per_page=100", run_path]
    ref = {"id": 123, "full_name": f"{OWNER}/{REPO}"}
    info = {"id": RUN, "workflow_id": 42, "run_attempt": 1, "head_sha": SHA,
            "head_branch": "main", "path": WORKFLOW, "event": "workflow_dispatch",
            "status": "completed", "conclusion": "success", "repository": ref,
            "head_repository": ref}
    job = {"id": 456, "run_id": RUN, "run_attempt": 1, "head_sha": SHA,
           "name": "Mandor sandbox acceptance", "status": "completed", "conclusion": "success",
           "steps": [{"name": "Check runner arithmetic", "status": "completed",
                      "conclusion": "success"}]}
    payloads = [ref, {"sha": SHA}, info, {"total_count": 1, "jobs": [job]}, info]
    if scenario == "foreign":
        payloads[0] = {**ref, "id": 555}
    if scenario == "drift":
        payloads[-1] = {**info, "run_attempt": 2}
    if scenario == "pending":
        payloads[2] = {**info, "status": "queued", "conclusion": None}
    if scenario == "failed":
        payloads[2] = {**info, "status": "completed", "conclusion": "failure"}
    if scenario == "unknown":
        payloads[2] = {**info, "status": "future_status", "conclusion": None}

    class Connection:
        def __init__(self, host, **options):
            assert host == "api.github.com" and 0 < options["timeout"] <= 30
            self.payload = None

        def close(self):
            pass

        def request(self, method, url, body=None, headers=None):
            idx = len(seen)
            assert idx < len(calls)
            assert method == "GET" and body is None and url == calls[idx]
            assert {k.lower(): v for k, v in headers.items()}["authorization"] == f"Bearer {TOKEN}"
            self.payload = payloads[idx]
            seen.append(url)

        def getresponse(self):
            return Response(json.dumps(self.payload).encode("ascii"))

    return Connection


def call(entry, args):
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = entry(args)
        except SystemExit as exc:
            code = exc.code
    assert TOKEN not in stdout.getvalue() + stderr.getvalue()
    return code


def deny(*args, **kwargs):
    raise AssertionError("unexpected networking")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--wheel", action="store_true")
    args = parser.parse_args()
    dist = metadata.distribution("mandor")
    ep, = [ep for ep in dist.entry_points if ep.group == "console_scripts" and ep.name == "mandor"]
    entry = ep.load()
    import mandor

    if args.wheel:
        assert Path(mandor.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    from mandor.dashboard.model import Denied
    from mandor.dashboard.pilot import SandboxDesk
    from mandor.project_access import Role

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg = root / "config.json"
        base = ["sandbox", "observe", "--config", str(cfg), "--run-id", str(RUN), "--attempt", "1"]
        with patch.dict(os.environ, {"MANDOR_GITHUB_TOKEN": TOKEN}, clear=True), \
                patch("socket.getaddrinfo", deny), patch("socket.socket.connect", deny):
            assert call(entry, ["sandbox", "init", "--config", str(cfg)]) == 0
            cfg.write_text(json.dumps(CONFIG))
            cfg.chmod(0o600)
            assert call(entry, ["sandbox", "doctor", "--config", str(cfg)]) == 0
            registry = ["plugins", "--db", str(root / "plugins.db"), "--project", CONFIG["project_id"]]
            assert call(entry, [*registry, "install", "github-actions", "--ref",
                                "mode_ref=policy://operator/consent"]) == 0
            assert call(entry, [*registry, "enable", "github-actions", "--expected", "1"]) == 0
            assert call(entry, [*registry, "pin", "github-actions", "--run", "verified"]) == 0
            via_plugin = root / "plugin-observation.json"
            plugin = [*registry, "invoke", "github-actions", "--run", "verified", "--revision", "2",
                      *base[2:], "--evidence", str(via_plugin)]
            assert call(entry, plugin) == 1 and not via_plugin.exists()
            seen = []
            with patch("http.client.HTTPSConnection", wire("ok", seen)):
                assert call(entry, [*plugin, "--allow-network"]) == 0
            assert len(seen) == 5 and json.loads(via_plugin.read_text()) == EXPECTED
            no = root / "no-opt-in.json"
            assert call(entry, base + ["--evidence", str(no)]) != 0 and not no.exists()
            for scenario, expected_calls in [
                ("ok", 5), ("foreign", 1), ("drift", 5), ("pending", 3),
                ("failed", 3), ("unknown", 3),
            ]:
                seen = []
                dst = root / f"{scenario}.json"
                with patch("http.client.HTTPSConnection", wire(scenario, seen)):
                    rc = call(entry, base + ["--allow-network", "--evidence", str(dst)])
                assert len(seen) == expected_calls, (scenario, len(seen))
                if scenario in ("foreign", "drift"):
                    assert rc != 0 and not dst.exists(), scenario
                    continue
                state, reason, code = {
                    "ok": ("succeeded", "acceptance_job_passed", 0),
                    "pending": ("pending", "awaiting_runner", 3),
                    "failed": ("failed", "run_not_successful", 1),
                    "unknown": ("unknown", "unrecognized_run_state", 3),
                }[scenario]
                assert rc == code and stat.S_IMODE(dst.stat().st_mode) == 0o600
                assert json.loads(dst.read_text()) == {**EXPECTED, "state": state, "reason": reason}
                before = dst.read_bytes()
                with patch("http.client.HTTPSConnection", deny):
                    assert call(entry, base + ["--allow-network", "--evidence", str(dst)]) == 1
                assert dst.read_bytes() == before
                desk = SandboxDesk.load(cfg, dst, "preview-local", Role.AUDITOR, RUN, 1)
                view = desk.overview()
                assert view["mode"] == "sandbox_observation" and view["state"] == state
                assert view["publish_authorized"] is False and view["release_authorized"] is False
                for project, role, run in [
                    ("foreign-project", Role.AUDITOR, RUN),
                    ("preview-local", Role.WORKER, RUN),
                    ("preview-local", Role.AUDITOR, RUN + 1),
                ]:
                    try:
                        SandboxDesk.load(cfg, dst, project, role, run, 1).overview()
                    except Denied:
                        continue
                    raise AssertionError("desk accepted unbound identity")
    print("Installed CLI: six bounded scenarios, immutable evidence and desk scope verified.")


if __name__ == "__main__":
    main()
