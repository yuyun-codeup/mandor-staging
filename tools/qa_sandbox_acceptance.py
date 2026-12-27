"""Offline acceptance of the installed sandbox CLI, at the HTTPS wire boundary."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sqlite3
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

    if scenario.startswith("review_"):
        # GitHub may omit run_attempt on job objects. The actual attempt-specific route and
        # second run read are still compulsory; don't rely on a fixture-only job field.
        job.pop("run_attempt")
        api = f"https://api.github.com{prefix}"
        pr = {"number": 2, "id": 1002, "state": "open", "draft": False, "merged": False,
              "user": {"id": 13}, "base": {"repo": ref},
              "head": {"repo": ref, "sha": SHA, "ref": "main"}}
        if scenario == "review_head_drift":
            pr["head"] = {**pr["head"], "sha": "b" * 40}
        calls += [f"{prefix}/issues/1", f"{prefix}/pulls/2",
                  f"{prefix}/pulls/2/reviews?per_page=100", f"{prefix}/pulls/2"]
        payloads += [{"number": 1, "id": 1001, "state": "open", "repository_url": api,
                      "body": "private raw review text"}, pr,
                     [{"id": 3, "user": {"id": 14, "type": "User"}, "state": "APPROVED",
                       "commit_id": SHA, "submitted_at": "2026-01-01T00:00:03Z",
                       "pull_request_url": f"{api}/pulls/2", "body": "private raw review text"}],
                     pr]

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


def capture(entry, args):
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = entry(args)
        except SystemExit as exc:
            code = exc.code
    assert TOKEN not in stdout.getvalue() + stderr.getvalue()
    assert "private raw review text" not in stdout.getvalue() + stderr.getvalue()
    return code, stdout.getvalue()


def call(entry, args):
    return capture(entry, args)[0]


def accepted(entry, args):
    code, stdout = capture(entry, args)
    assert code == 0, (args[1], code)
    return json.loads(stdout)


def review_maildir(entry, root, cfg):
    """Use only installed entry points for all mutations and reopen a real private mailbox."""
    obs = root / "ok.json"

    def command(directory, reviewer):
        return ["sandbox", "review", "--config", str(cfg), "--observation", str(obs),
                "--store-dir", str(directory), "--issue", "1", "--pr", "2",
                "--reviewer-id", str(reviewer), "--run-id", str(RUN), "--attempt", "1",
                "--allow-network"]

    primary, mailbox = root / "review-store", root / "maildir"
    seen = []
    with patch("http.client.HTTPSConnection", wire("review_ok", seen)):
        first = accepted(entry, command(primary, 14))
    assert len(seen) == 9 and first["sequence"] == 1 and first["replay"] is False
    report = first["observation"]
    assert report["decision"] == "approval_observed" and report["reviewer_id"] == 14
    assert report["head_sha"] == SHA and report["run_id"] == RUN
    assert report["publish_authorized"] is False and report["release_authorized"] is False
    seen = []
    with patch("http.client.HTTPSConnection", wire("review_ok", seen)):
        replay = accepted(entry, command(primary, 14))
    assert len(seen) == 9 and replay == {**first, "replay": True}

    for reviewer, scenario, expected_calls in [(99, "review_ok", 9), (14, "review_head_drift", 7)]:
        other = root / f"unbound-{reviewer}"
        seen = []
        with patch("http.client.HTTPSConnection", wire(scenario, seen)):
            code, stdout = capture(entry, command(other, reviewer))
        assert len(seen) == expected_calls
        if scenario == "review_ok":
            rejected = json.loads(stdout)["observation"]
            assert code == 0 and rejected["decision"] == "no_review"
            assert rejected["publish_authorized"] is False and rejected["release_authorized"] is False
        else:
            assert code != 0 and not stdout.strip()
            with sqlite3.connect(f"file:{other / 'mandor-review.sqlite'}?mode=ro", uri=True) as conn:
                assert conn.execute("SELECT count(*) FROM outbox_events").fetchone() == (0,)

    shared = ["--config", str(cfg), "--store-dir", str(primary), "--maildir", str(mailbox)]
    notify = ["sandbox", "notify", *shared, "--event-id", first["event_id"]]
    with patch("http.client.HTTPSConnection", deny):
        assert call(entry, ["sandbox", "notify-init", *shared]) != 0 and not mailbox.exists()
        assert accepted(entry, ["sandbox", "notify-init", *shared,
                                "--confirm-local-maildir"])["delivery"] == "enrolled"
        assert accepted(entry, notify)["delivery"] == "delivered"
        paths = list((mailbox / "new").iterdir())
        assert len(paths) == 1
        content = paths[0].read_bytes()
        assert (f"Artifact-SHA256: {first['artifact_sha256']}".encode() in content
                and b"Decision: approval_observed" in content and b"Publish authorized: false" in content)
        assert TOKEN.encode() not in content and b"private raw review text" not in content
        # A reader moving new -> cur must not cause a second delivery on restart.
        paths[0].rename(mailbox / "cur" / (paths[0].name + ":2,S"))
        assert accepted(entry, notify)["delivery"] == "already_delivered"
        assert list((mailbox / "new").iterdir()) == [] and len(list((mailbox / "cur").iterdir())) == 1
        bad = root / "other-project.json"
        bad.write_text(json.dumps({**CONFIG, "project_id": "foreign-project"}))
        bad.chmod(0o600)
        foreign = ["sandbox", "notify", "--config", str(bad), "--store-dir", str(primary),
                   "--maildir", str(mailbox), "--event-id", first["event_id"]]
        assert call(entry, foreign) != 0
    with sqlite3.connect(f"file:{primary / 'mandor-review.sqlite'}?mode=ro", uri=True) as conn:
        for table, count in [("outbox_events", 1), ("outbox_deliveries", 1), ("audit_records", 1),
                             ("sandbox_review_tasks", 1), ("sandbox_review_runs", 1),
                             ("tasks", 0), ("runs", 0), ("publish_operations", 0)]:
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (count,), table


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
            review_maildir(entry, root, cfg)
    print("Installed CLI: Actions, scoped review, durable Maildir replay, and desk verified.")


if __name__ == "__main__":
    main()
