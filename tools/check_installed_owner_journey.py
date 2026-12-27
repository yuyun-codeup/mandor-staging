"""Run owner acceptance from the actual installed wheel outside the project tree.

Only the listed test witnesses and test fixtures are copied. The wheel is not
editable and the subprocess receives no provider credentials.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree

WITNESSES = ("test_owner_test_journey.py", "test_owner_acceptance_independent.py",
             "test_owner_task_cli.py")
SUPPORT = ("test_grok_review.py", "test_sandbox_draft.py", "test_sandbox_webhook.py",
           "test_claude_owner.py")
# Runs inside the disposable test directory, not the package or operator's workflow.
GUARD = '''import ipaddress
import pathlib
import socket
import sys

import mandor
import pytest

assert pathlib.Path(mandor.__file__).resolve().is_relative_to(pathlib.Path(sys.prefix).resolve())


@pytest.fixture(autouse=True)
def loopback_qa_only(monkeypatch):
    original_connect = socket.socket.connect
    original_lookup = socket.getaddrinfo

    def local(host):
        if host in ("localhost", "127.0.0.1", "::1"):
            return
        try:
            valid = ipaddress.ip_address(host).is_loopback
        except (TypeError, ValueError):
            valid = False
        assert valid, "unexpected non-loopback connection or name resolution"

    def protected_connect(sock, addr):
        assert sock.family in (socket.AF_INET, socket.AF_INET6), "unexpected socket family"
        local(addr[0])
        return original_connect(sock, addr)

    def protected_lookup(host, *args, **kwargs):
        local(host)
        return original_lookup(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", protected_connect)
    monkeypatch.setattr(socket, "getaddrinfo", protected_lookup)
'''


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkout", required=True, type=Path)
    args = parser.parse_args()
    source = args.checkout.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="mandor-installed-journey-") as tmp:
        fresh = Path(tmp).resolve()
        if fresh.is_relative_to(source):
            raise RuntimeError("test directory must be outside the checkout")
        home = fresh / "home"
        home.mkdir(mode=0o700)
        for name in (*WITNESSES, *SUPPORT):
            shutil.copyfile(source / "tests" / name, fresh / name)
        fixture = Path("fixtures/specify/workflow.yml")
        (fresh / fixture.parent).mkdir(parents=True)
        shutil.copyfile(source / "tests" / fixture, fresh / fixture)
        (fresh / "conftest.py").write_text(GUARD, encoding="utf-8")
        junit = fresh / "results.xml"
        env = {
            "PATH": os.defpath,
            "HOME": str(home),
            "TMPDIR": str(fresh),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ALLOW_PROTOCOL": "",
            "LC_ALL": "C.UTF-8",
        }
        subprocess.run(
            [sys.executable, "-I", "-m", "pytest", "-q", *WITNESSES, "--rootdir", str(fresh),
             "--junitxml", str(junit)],
            cwd=fresh, env=env, check=True, timeout=180,
        )
        rows = ElementTree.parse(junit).findall(".//testcase")
        names = {row.attrib["name"] for row in rows}
        required = {
                    "test_nonexistent_tracker_never_reaches_paid_adapter",
                    "test_canonical_mode_never_calls_direct_provider",
                    "test_tracker_identity_rechecked_before_provider_spend",
                    "test_timeout_never_redispatches_paid_run",
                    "test_scheduler_receipt_import_into_same_owner_session",
                    "test_cli_provider_once_wrong_cred_and_changed_replay",
                    "test_reconcile_already_billed_native_result_after_disable"}
        provider_cases = {name for name in names if name.startswith("test_complete_journey_same_bytes_not_same_head[")}
        expected_providers = {"codex", "claude", "grok", "grok_lost"}
        observed_providers = {name.partition("[")[2].split("-")[0] for name in provider_cases}
        if observed_providers != expected_providers:
            raise RuntimeError("missing named provider or ambiguous-return case")
        if not required <= names or any(any(row.find(t) is not None for t in (
            "failure", "error", "skipped")) for row in rows):
            raise RuntimeError("an installed-wheel acceptance witness is missing or not green")
        print(f"Installed-wheel journey: {len(rows)} tests passed, zero skips, loopback only.")


if __name__ == "__main__":
    main()
