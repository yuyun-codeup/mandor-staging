"""Deterministic PostgreSQL migration simulation with no network or DSN."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any


class DualWriteMismatch(RuntimeError):
    """The simulated replicas diverged and were rolled back."""


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class DualWriteReceipt:
    key: str
    digest: str
    rolled_back: bool = False

    def safe_dict(self) -> dict[str, object]:
        return {"key": self.key, "digest": self.digest, "rolled_back": self.rolled_back}


class FakeRelationalReplica:
    """In-memory stand-in; it has no connection string or external side effect."""

    def __init__(self) -> None:
        self.rows: dict[str, str] = {}

    def snapshot(self) -> dict[str, str]:
        return dict(self.rows)

    def restore(self, snapshot: dict[str, str]) -> None:
        self.rows = dict(snapshot)


class DualWriteSimulator:
    """Compare two local replicas and restore both snapshots on divergence."""

    def __init__(self) -> None:
        self.sqlite = FakeRelationalReplica()
        self.postgres = FakeRelationalReplica()

    def write(self, key: str, payload: Any, *, inject_mismatch: bool = False) -> DualWriteReceipt:
        if not isinstance(key, str) or not key.strip() or len(key) > 128:
            raise ValueError("key must be a bounded non-empty string")
        before_sqlite = self.sqlite.snapshot()
        before_postgres = self.postgres.snapshot()
        encoded = _canonical(payload)
        digest = _digest(encoded)
        self.sqlite.rows[key] = encoded
        self.postgres.rows[key] = encoded + " " if inject_mismatch else encoded
        if _digest(self.sqlite.rows[key]) != _digest(self.postgres.rows[key]):
            self.sqlite.restore(before_sqlite)
            self.postgres.restore(before_postgres)
            raise DualWriteMismatch("dual-write digest mismatch; both replicas rolled back")
        return DualWriteReceipt(key, digest)

    def read_equal(self, key: str) -> bool:
        return (
            key in self.sqlite.rows
            and key in self.postgres.rows
            and _digest(self.sqlite.rows[key]) == _digest(self.postgres.rows[key])
        )
