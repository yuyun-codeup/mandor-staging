"""Create an explicit, disposable dashboard sample; never open an existing database."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from contextlib import closing, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NoReturn

from mandor.config_sqlite import SQLiteConfigRegistry
from mandor.dashboard._sample_data import PROJECT, seed
from mandor.dashboard.snapshot import SealedSnapshot, Unavailable
from mandor.storage.sqlite import SQLiteStore

SAMPLE_FILENAME = "operator-sample.sqlite"


def _build(database: Path) -> None:
    os.close(os.open(database, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    with SQLiteStore.open(database) as store:
        seed(store, incident=True)
        revisions = SQLiteConfigRegistry(store, bound_project_id=PROJECT)
        for version in (1, 2):
            revisions.create_revision(
                project_id=PROJECT,
                revision_id=f"private-config-{version}",
                version=version,
                payload={"flag": version},
            )
        revisions.activate(PROJECT, "private-config-1")
        for number in range(16):
            store.create_task(
                f"private-record-{number:03d}", PROJECT, "never render this private title"
            )
    # Normalize only the database created above, after the store closed. Do
    # not remove sidecars to get a pass; a failed seal makes no public sample.
    with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True)) as conn:
        if (
            conn.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",)
            or conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]
            or conn.execute("PRAGMA foreign_key_check").fetchone() is not None
        ):
            raise Unavailable
    database.chmod(0o400)
    SealedSnapshot(database)


def create_sample(output_dir: Path) -> Path:
    """Publish one sealed example into a new mode-0700 directory without clobbering files."""
    candidate = output_dir.absolute()
    parent = candidate.parent.resolve(strict=True)
    parent_info = parent.stat()
    if parent_info.st_mode & 0o022 or (hasattr(os, "getuid") and parent_info.st_uid != os.getuid()):
        raise Unavailable
    destination = parent / candidate.name
    # mkdir is the exclusive claim, even for an empty directory or dangling link.
    destination.mkdir(mode=0o700)
    final = destination / SAMPLE_FILENAME
    published = False
    try:
        destination.chmod(0o700)
        with TemporaryDirectory(prefix=".sample-build-", dir=destination) as raw:
            workspace = Path(raw)
            workspace.chmod(0o700)
            database = workspace / SAMPLE_FILENAME
            _build(database)
            identity = database.stat()
            # Atomic no-replace publication on the same filesystem. The second
            # link lives only until the private build directory is removed.
            os.link(database, final, follow_symlinks=False)
            published = True
        SealedSnapshot(final)
    except Exception:
        if published:
            with suppress(OSError):
                if os.path.samestat(final.lstat(), identity):
                    final.unlink()
        with suppress(OSError):
            destination.rmdir()
        raise
    return final


class _SampleParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # Do not echo arguments or paths supplied by the caller into CI logs.
        super().error("use --output-dir with a new local destination")


def main(argv: list[str] | None = None) -> int:
    parser = _SampleParser(
        prog="python -m mandor.dashboard.sample",
        description="Create one synthetic SQLite sample for the read-only Mandor dashboard.",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--output-dir", required=True, type=Path, help="new directory inside a trusted local parent"
    )
    args = parser.parse_args(argv)
    try:
        create_sample(args.output_dir)
    except (OSError, ValueError, sqlite3.Error, Unavailable):
        print(
            "Sample not created: use a new directory inside a trusted writable local parent.",
            file=sys.stderr,
        )
        return 2
    print(f"Created {SAMPLE_FILENAME} for project {PROJECT} (synthetic, sealed, local only).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
