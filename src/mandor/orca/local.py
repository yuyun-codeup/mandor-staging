"""Narrow POSIX transport for a trusted, pinned, already-installed local Orca CLI."""

from __future__ import annotations

import hashlib
import os
import selectors
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path

from .contract import MAX_BYTES, VERSION, OrcaError, Scope, check_repo, check_status, doc

# Exact upstream wrapper bytes at stablyai/orca v1.4.318. No PATH discovery.
_WRAPPERS = {
    "linux": ("orca-ide", "69168716347ce2b8dad589ab00a55150b2f9ec03ad21c65cbeaf312cf30418b6"),
    "darwin": ("orca", "f574e13cf25c100ea75b70fc7e3b70968d5295c5088c2fec297de3c7230223c3"),
}
# Support system-managed installations only. Hashing a wrapper next to arbitrary
# workspace content would NOT authenticate the program the wrapper starts.
_INSTALLATIONS = {
    "darwin": (Path("/Applications/Orca.app/Contents/Resources/bin/orca"),),
    "linux": tuple(
        Path(root) / "resources/bin/orca-ide"
        for root in (
            "/opt/Orca",
            "/opt/orca-ide",
            "/usr/lib/orca-ide",
            "/usr/lib/orca",
        )
    ),
}
DEADLINE_SECONDS = 5.0


def owned_path(path: Path, *, directory: bool, private: bool = False) -> Path:
    """Only canonical regular files/directories owned by the OS user or root."""
    if os.name != "posix":
        raise OrcaError("platform_unsupported")
    try:
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise OrcaError("unsafe_path")
        uid = os.geteuid()
        for parent in (path, *path.parents):
            info = parent.lstat()
            if info.st_uid not in {0, uid}:
                raise OrcaError("unsafe_path")
            if parent == path:
                expected = stat.S_ISDIR if directory else stat.S_ISREG
                if not expected(info.st_mode) or (
                    private and (info.st_uid != uid or info.st_mode & 0o077)
                ):
                    raise OrcaError("unsafe_path")
            elif not stat.S_ISDIR(info.st_mode):
                raise OrcaError("unsafe_path")
            # A root-owned sticky ancestor (e.g. /tmp) cannot replace the owned child.
            if info.st_mode & 0o022 and not (
                parent != path and info.st_uid == 0 and info.st_mode & stat.S_ISVTX
            ):
                raise OrcaError("unsafe_path")
    except (OSError, RuntimeError, ValueError) as exc:
        if isinstance(exc, OrcaError):
            raise
        raise OrcaError("path_unavailable") from None
    return path


def read_file(path: Path, *, limit: int = MAX_BYTES, private: bool = False) -> bytes:
    owned_path(path, directory=False, private=private)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as src:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OrcaError("unsafe_path")
            data = src.read(limit + 1)
    except OSError:
        raise OrcaError("path_unavailable") from None
    if len(data) > limit:
        raise OrcaError("output_limit")
    return data


class _Call(Enum):
    VERSION = auto()
    STATUS = auto()
    REPO = auto()


def _profile_parent() -> Path:
    import pwd

    return Path(pwd.getpwuid(os.geteuid()).pw_dir) / ".config/mandor/orca-profiles"


@dataclass(frozen=True)
class Desktop:
    executable: Path
    profile: Path

    def check(self, scope: Scope) -> None:
        wrapper = _WRAPPERS.get(sys.platform)
        if wrapper is None:
            raise OrcaError("platform_unsupported")
        # Operator supplies real wrapper inside the trusted installation, not a registered symlink.
        binary = self.executable
        if binary not in _INSTALLATIONS[sys.platform]:
            raise OrcaError("untrusted_installation")
        if (
            binary.name != wrapper[0]
            or not binary.is_absolute()
            or binary.is_relative_to(scope.repo_root)
            or binary.is_relative_to(scope.worktree_root)
            or self.profile.is_relative_to(scope.repo_root)
            or self.profile.is_relative_to(scope.worktree_root)
            or self.profile.parent != _profile_parent()
            or self.profile.name != scope.project
        ):
            raise OrcaError("unsafe_binding")
        owned_path(self.profile, directory=True, private=True)
        digest = hashlib.sha256(read_file(binary, limit=16384)).hexdigest()
        if digest != wrapper[1] or not os.access(binary, os.X_OK):
            raise OrcaError("launcher_mismatch")


def _run(desktop: Desktop, op: _Call, scope: Scope, deadline: float) -> bytes:
    """Construct every argv internally. No generic runner, stderr echo, stdin, shell, or inherited env."""
    import pwd

    commands = {
        _Call.VERSION: ("--version",),
        _Call.STATUS: ("status", "--environment", "local", "--json"),
        _Call.REPO: (
            "repo",
            "show",
            "--repo",
            f"id:{scope.repo_id}",
            "--environment",
            "local",
            "--json",
        ),
    }
    if time.monotonic() >= deadline:
        raise OrcaError("deadline")
    try:
        proc = subprocess.Popen(
            (str(desktop.executable), *commands[op]),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd="/",
            shell=False,
            close_fds=True,
            start_new_session=True,
            env={
                "PATH": os.defpath,
                "LC_ALL": "C",
                "HOME": pwd.getpwuid(os.geteuid()).pw_dir,
                "ORCA_USER_DATA_PATH": str(desktop.profile),
                "ORCA_DISABLE_BUN_AOT_RUNTIME": "1",
            },
        )
    except OSError:
        raise OrcaError("cli_unavailable") from None
    assert proc.stdout is not None
    data = bytearray()
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while True:
                left = deadline - time.monotonic()
                if left <= 0 or not selector.select(timeout=left):
                    raise OrcaError("deadline")
                chunk = os.read(proc.stdout.fileno(), min(8192, MAX_BYTES + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > MAX_BYTES:
                    raise OrcaError("output_limit")
        try:
            rc = proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise OrcaError("deadline") from None
        if rc != 0:
            raise OrcaError("runtime_unavailable")
        return bytes(data)
    finally:
        proc.stdout.close()
        # Reap the launcher's private group on failure (including abandoned writers).
        if proc.poll() is None or sys.exc_info()[0] is not None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()


def observe(desktop: Desktop, scope: Scope) -> dict[str, object]:
    """Observe one separately authorized local profile, without live worktree discovery."""
    desktop.check(scope)
    deadline = time.monotonic() + DEADLINE_SECONDS
    if _run(desktop, _Call.VERSION, scope, deadline).strip() != VERSION.encode("ascii"):
        raise OrcaError("unsupported_version")
    check_status(doc(_run(desktop, _Call.STATUS, scope, deadline)), scope)
    check_repo(doc(_run(desktop, _Call.REPO, scope, deadline)), scope)
    # A restart after resolving the repo invalidates the entire combined observation.
    check_status(doc(_run(desktop, _Call.STATUS, scope, deadline)), scope)
    return {
        "schema": 1,
        "source": "local_cli",
        "app_version": VERSION,
        "repo_scope": "matched",
        "worktree_discovery": "snapshot_only",
        "publish_authorized": False,
    }
