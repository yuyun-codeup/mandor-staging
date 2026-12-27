"""Seal one explicit repository blob for operator-authorized paid review."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
from pathlib import Path, PurePosixPath

LIMIT = 16384
EXTENSIONS = {".py", ".ts", ".tsx", ".js", ".jsx", ".rs", ".go", ".java"}


class ReviewError(ValueError):
    """Only internal bounded codes may be displayed."""


def git_blob(repo: Path, revision: str, name: str, expected: str) -> bytes:
    if not re.fullmatch("[0-9a-f]{40}", revision) or not re.fullmatch("[0-9a-f]{64}", expected):
        raise ReviewError("invalid_pin")
    path = PurePosixPath(name)
    if (len(name) > 180 or str(path) != name or path.is_absolute()
        or path.suffix not in EXTENSIONS or not path.parts
        or any(not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", p) for p in path.parts)):
        raise ReviewError("invalid_source_path")
    if not stat.S_ISDIR((repo / ".git").lstat().st_mode):
        raise ReviewError("standalone_checkout_required")
    env = {
        "PATH": os.defpath, "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1",
        "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C",
    }

    def git(*args: str) -> bytes:
        result = subprocess.run(
            ["/usr/bin/git", "--no-pager", "--no-replace-objects", "--git-dir",
             str((repo / ".git").absolute()), *args],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, cwd="/", check=False, timeout=8,
        )
        if result.returncode or len(result.stdout) > LIMIT:
            raise ReviewError("git_read_failed")
        return result.stdout

    if git("rev-parse", "--verify", "HEAD").strip() != revision.encode():
        raise ReviewError("revision_mismatch")
    row = git("ls-tree", "--full-tree", "-z", revision, "--", name)
    match = re.fullmatch(rb"100(?:644|755) blob ([0-9a-f]{40})\t" + re.escape(name.encode()) + b"\x00", row)
    if not match:
        raise ReviewError("not_a_pinned_regular_source")
    oid = match[1].decode()
    size = git("cat-file", "-s", oid).strip()
    if not size.isdigit() or not 0 < int(size) <= LIMIT:
        raise ReviewError("source_size")
    data = git("cat-file", "blob", oid)
    if len(data) != int(size) or hashlib.sha256(data).hexdigest() != expected:
        raise ReviewError("content_mismatch")
    try:
        content = data.decode("utf-8")
    except UnicodeError:
        raise ReviewError("non_text_source") from None
    if any(not c.isprintable() and c not in "\r\n\t" for c in content):
        raise ReviewError("non_text_source")
    if re.search(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:sk-|gh[pousr]_|github_pat_)[\w-]{8,}"
        r"|(?:password|api[_-]?key|access[_-]?token|secret)\s*[:=]\s*[\"'][^\"'\s]{6,}",
        content, re.IGNORECASE,
    ):
        raise ReviewError("possible_secret")
    return data
