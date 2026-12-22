"""Pin a sealed, operator-created rollback-format backup, never a live SQLite writer."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path


class Unavailable(Exception):
    """A source is absent, unsealed, stale or incompatible; no data may be returned."""


def _identity(path: Path) -> tuple[int, ...]:
    # Only a trusted OS user may prepare or replace files in this directory.
    # These checks detect accidents, not a hostile operator or filesystem.
    try:
        directory = path.parent.stat()
        if directory.st_mode & 0o022 or any(
            os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")
        ):
            raise Unavailable
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_mode & 0o222
                or info.st_nlink != 1
                or (hasattr(os, "getuid") and info.st_uid != os.getuid())
            ):
                raise Unavailable
            header = os.read(fd, 100)
            # SQLite rollback journaling has format 1 for both bytes. A frozen
            # WAL main file alone does not demonstrate all committed frames.
            if (
                len(header) != 100
                or header[:16] != b"SQLite format 3\0"
                or header[18:20] != b"\x01\x01"
            ):
                raise Unavailable
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
        finally:
            os.close(fd)
    except OSError:
        raise Unavailable from None


@dataclass(frozen=True)
class SealedSnapshot:
    path: Path
    identity: tuple[int, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        candidate = self.path.absolute()
        if candidate.is_symlink():
            raise Unavailable
        # Pin the trusted directory's canonical path; never follow a final symlink.
        path = candidate.parent.resolve() / candidate.name
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "identity", _identity(path))

    def check(self):
        if _identity(self.path) != self.identity:
            raise Unavailable

    @contextmanager
    def reading(self) -> Iterator[Path]:
        self.check()
        yield self.path
        self.check()
