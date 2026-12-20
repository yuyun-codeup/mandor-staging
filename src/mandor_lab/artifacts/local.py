"""Immutable, content-addressed local artifact storage."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.observability.redaction import redact


@dataclass(frozen=True)
class ArtifactRef:
    """Stable metadata for a content-addressed artifact."""

    digest: str
    size_bytes: int
    media_type: str
    classification: str
    uri: str
    producer_attempt_id: str | None = None


class LocalArtifactStore:
    """Store artifacts as immutable SHA-256 blobs with JSON sidecar metadata."""

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    def put_bytes(
        self,
        content: bytes,
        *,
        media_type: str = "application/octet-stream",
        classification: str = "internal",
        producer_attempt_id: str | None = None,
    ) -> ArtifactRef:
        digest = hashlib.sha256(content).hexdigest()
        directory = self._root / digest[:2]
        directory.mkdir(parents=True, exist_ok=True)
        content_path, metadata_path = self._paths(digest)
        metadata = {
            "digest": digest,
            "size_bytes": len(content),
            "media_type": media_type,
            "classification": classification,
            "producer_attempt_id": producer_attempt_id,
        }
        self._link_immutable(content_path, content)
        self._link_immutable(
            metadata_path,
            json.dumps(redact(metadata), sort_keys=True, separators=(",", ":")).encode(),
        )
        return ArtifactRef(
            digest,
            len(content),
            media_type,
            classification,
            f"artifact://sha256/{digest}",
            producer_attempt_id,
        )

    def get_bytes(self, artifact: str | ArtifactRef) -> bytes:
        digest = artifact.digest if isinstance(artifact, ArtifactRef) else artifact
        self._validate_digest(digest)
        path, _ = self._paths(digest)
        try:
            content = path.read_bytes()
        except FileNotFoundError as exc:
            raise DomainError(
                ErrorCode.ARTIFACT_MISSING,
                "Artifact content is missing",
                details={"digest": digest},
            ) from exc
        self._assert_digest(digest, content)
        return content

    def get_metadata(self, artifact: str | ArtifactRef) -> ArtifactRef:
        digest = artifact.digest if isinstance(artifact, ArtifactRef) else artifact
        self._validate_digest(digest)
        _, metadata_path = self._paths(digest)
        try:
            raw = json.loads(metadata_path.read_text())
        except FileNotFoundError as exc:
            raise DomainError(
                ErrorCode.ARTIFACT_MISSING,
                "Artifact metadata is missing",
                details={"digest": digest},
            ) from exc
        if raw.get("digest") != digest or int(raw.get("size_bytes", -1)) < 0:
            raise DomainError(
                ErrorCode.CONFLICT,
                "Artifact metadata does not match its content address",
                details={"digest": digest},
            )
        return ArtifactRef(
            raw["digest"],
            int(raw["size_bytes"]),
            raw["media_type"],
            raw["classification"],
            f"artifact://sha256/{raw['digest']}",
            raw.get("producer_attempt_id"),
        )

    def exists(self, artifact: str | ArtifactRef) -> bool:
        digest = artifact.digest if isinstance(artifact, ArtifactRef) else artifact
        self._validate_digest(digest)
        path, _ = self._paths(digest)
        return path.is_file()

    def _paths(self, digest: str) -> tuple[Path, Path]:
        directory = self._root / digest[:2]
        content_path = directory / digest
        return content_path, directory / f"{digest}.json"

    @staticmethod
    def _validate_digest(digest: str) -> None:
        if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                "Artifact digest must be a lowercase SHA-256 hex string",
            )

    @staticmethod
    def _assert_digest(digest: str, content: bytes) -> None:
        if hashlib.sha256(content).hexdigest() != digest:
            raise DomainError(
                ErrorCode.CONFLICT,
                "Artifact content hash does not match its address",
                details={"digest": digest},
            )

    @staticmethod
    def _link_immutable(path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: str | None = None
        try:
            descriptor, temporary_path = tempfile.mkstemp(
                prefix=".pending-",
                dir=path.parent,
            )
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temporary_path, path)
            except FileExistsError:
                if path.read_bytes() != content:
                    raise DomainError(
                        ErrorCode.CONFLICT,
                        "Immutable artifact metadata or content differs",
                        details={"path": str(path)},
                    )
        finally:
            if temporary_path is not None:
                try:
                    os.unlink(temporary_path)
                except FileNotFoundError:
                    pass
