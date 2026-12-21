"""Provider-neutral fake object storage with content addressing and retention.

This module is deliberately local/fake-only. It does not perform network,
credential, provider, deployment, publish, or production operations.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from mandor_lab.observability.redaction import redact


class ArtifactStoreError(RuntimeError):
    """Base class for safe artifact-store failures."""


class ArtifactNotFound(ArtifactStoreError):
    """Raised when an artifact is absent or outside the project scope."""


class ArtifactIntegrityError(ArtifactStoreError):
    """Raised when content or an expected digest does not match."""


class ArtifactStateError(ArtifactStoreError):
    """Raised when an operation violates artifact lifecycle state."""


class ArtifactRetentionError(ArtifactStateError):
    """Raised when retention or legal hold prevents deletion."""


def _project_id(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("project_id must be a non-empty string")
    return value.strip()


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


def _safe_metadata(value: Mapping[str, Any] | None) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError("metadata must be a mapping")
    safe = redact(dict(value))
    try:
        json.dumps(safe, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    except (TypeError, ValueError) as error:
        raise TypeError("metadata must be JSON serializable") from error
    return safe


@dataclass(frozen=True)
class ArtifactHandle:
    """Safe metadata for a finalized content-addressed artifact."""

    project_id: str
    digest: str
    size: int
    content_type: str
    metadata: Mapping[str, Any]
    finalized_at: datetime
    retention_until: datetime | None
    hold: bool = False
    tombstoned: bool = False

    def safe_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "digest": self.digest,
            "size": self.size,
            "content_type": self.content_type,
            "metadata": _safe_metadata(self.metadata),
            "finalized_at": self.finalized_at.isoformat(),
            "retention_until": (
                self.retention_until.isoformat() if self.retention_until is not None else None
            ),
            "hold": self.hold,
            "tombstoned": self.tombstoned,
        }


@dataclass(frozen=True)
class ArtifactAudit:
    action: str
    project_id: str
    digest: str | None
    occurred_at: datetime
    details: Mapping[str, Any]

    def safe_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "project_id": self.project_id,
            "digest": self.digest,
            "occurred_at": self.occurred_at.isoformat(),
            "details": _safe_metadata(self.details),
        }


@dataclass
class _PendingUpload:
    project_id: str
    content_type: str
    metadata: dict[str, Any]
    retention_until: datetime | None
    hold: bool
    chunks: list[bytes]


@dataclass
class _StoredArtifact:
    handle: ArtifactHandle
    content: bytes


class FakeObjectStorage:
    """Deterministic in-memory object storage for local and contract tests."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._uploads: dict[str, _PendingUpload] = {}
        self._objects: dict[tuple[str, str], _StoredArtifact] = {}
        self._audit: list[ArtifactAudit] = []

    def _now(self) -> datetime:
        value = self._clock()
        normalised = _utc(value)
        if normalised is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return normalised

    def _record(
        self,
        action: str,
        project_id: str,
        digest: str | None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self._audit.append(
            ArtifactAudit(action, project_id, digest, self._now(), _safe_metadata(details))
        )

    def begin_upload(
        self,
        project_id: str,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, Any] | None = None,
        retention_until: datetime | None = None,
        hold: bool = False,
    ) -> str:
        project = _project_id(project_id)
        if not isinstance(content_type, str) or not content_type.strip():
            raise ValueError("content_type must be a non-empty string")
        if not isinstance(hold, bool):
            raise TypeError("hold must be a boolean")
        upload_id = "upload-" + secrets.token_hex(12)
        self._uploads[upload_id] = _PendingUpload(
            project,
            content_type.strip(),
            _safe_metadata(metadata),
            _utc(retention_until),
            hold,
            [],
        )
        self._record("upload_started", project, None, {"upload_id": upload_id})
        return upload_id

    def write(self, upload_id: str, chunk: bytes | bytearray | memoryview) -> None:
        pending = self._uploads.get(upload_id)
        if pending is None:
            raise ArtifactStateError("upload is unknown or already finalized")
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise TypeError("upload content must be bytes-like")
        pending.chunks.append(bytes(chunk))

    def finalize(self, upload_id: str, *, expected_digest: str | None = None) -> ArtifactHandle:
        pending = self._uploads.get(upload_id)
        if pending is None:
            raise ArtifactStateError("upload is unknown or already finalized")
        content = b"".join(pending.chunks)
        digest = hashlib.sha256(content).hexdigest()
        if expected_digest is not None and expected_digest != digest:
            self._record(
                "finalize_rejected",
                pending.project_id,
                digest,
                {"reason": "digest_mismatch"},
            )
            raise ArtifactIntegrityError("expected digest does not match content")
        key = (pending.project_id, digest)
        existing = self._objects.get(key)
        if existing is not None:
            if existing.handle.tombstoned:
                raise ArtifactStateError("tombstoned digest cannot be reused")
            del self._uploads[upload_id]
            self._record("finalize_idempotent", pending.project_id, digest, {})
            return existing.handle

        handle = ArtifactHandle(
            project_id=pending.project_id,
            digest=digest,
            size=len(content),
            content_type=pending.content_type,
            metadata=dict(pending.metadata),
            finalized_at=self._now(),
            retention_until=pending.retention_until,
            hold=pending.hold,
        )
        self._objects[key] = _StoredArtifact(handle, content)
        del self._uploads[upload_id]
        self._record("finalized", pending.project_id, digest, {"size": len(content)})
        return handle

    def put(
        self,
        project_id: str,
        content: bytes | bytearray | memoryview,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, Any] | None = None,
        retention_until: datetime | None = None,
        hold: bool = False,
        expected_digest: str | None = None,
    ) -> ArtifactHandle:
        upload_id = self.begin_upload(
            project_id,
            content_type=content_type,
            metadata=metadata,
            retention_until=retention_until,
            hold=hold,
        )
        self.write(upload_id, content)
        return self.finalize(upload_id, expected_digest=expected_digest)

    def _stored(self, project_id: str, digest: str) -> _StoredArtifact:
        key = (_project_id(project_id), digest)
        stored = self._objects.get(key)
        if stored is None or stored.handle.tombstoned:
            raise ArtifactNotFound("artifact was not found")
        return stored

    def head(self, project_id: str, digest: str) -> ArtifactHandle:
        return self._stored(project_id, digest).handle

    def get(self, project_id: str, digest: str) -> bytes:
        return bytes(self._stored(project_id, digest).content)

    def set_hold(self, project_id: str, digest: str, hold: bool) -> ArtifactHandle:
        stored = self._stored(project_id, digest)
        if not isinstance(hold, bool):
            raise TypeError("hold must be a boolean")
        stored.handle = ArtifactHandle(
            **{**stored.handle.__dict__, "hold": hold}  # type: ignore[arg-type]
        )
        self._record("hold_updated", stored.handle.project_id, digest, {"hold": hold})
        return stored.handle

    def _delete(self, stored: _StoredArtifact, *, reason: str) -> ArtifactHandle:
        handle = stored.handle
        stored.handle = ArtifactHandle(**{**handle.__dict__, "tombstoned": True})  # type: ignore[arg-type]
        stored.content = b""
        self._record("tombstoned", handle.project_id, handle.digest, {"reason": reason})
        return stored.handle

    def delete(self, project_id: str, digest: str) -> ArtifactHandle:
        stored = self._stored(project_id, digest)
        now = self._now()
        handle = stored.handle
        if handle.hold:
            raise ArtifactRetentionError("legal hold prevents deletion")
        if handle.retention_until is not None and now < handle.retention_until:
            raise ArtifactRetentionError("retention period has not expired")
        return self._delete(stored, reason="explicit")

    def eligible_for_deletion(self, *, now: datetime | None = None) -> tuple[ArtifactHandle, ...]:
        current = _utc(now) if now is not None else self._now()
        assert current is not None
        return tuple(
            stored.handle
            for stored in self._objects.values()
            if not stored.handle.tombstoned
            and not stored.handle.hold
            and (
                stored.handle.retention_until is None
                or stored.handle.retention_until <= current
            )
        )

    def purge_expired(self, *, now: datetime | None = None) -> tuple[ArtifactHandle, ...]:
        candidates = self.eligible_for_deletion(now=now)
        deleted = []
        for candidate in candidates:
            stored = self._objects[(candidate.project_id, candidate.digest)]
            deleted.append(self._delete(stored, reason="retention_expired"))
        return tuple(deleted)

    def audit(self) -> tuple[ArtifactAudit, ...]:
        return tuple(self._audit)
