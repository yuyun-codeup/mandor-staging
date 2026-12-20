"""Typed configuration revisions with validation and policy-safe activation."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import RLock
from typing import Any

from mandor_lab.observability.redaction import redact

_REVISION_ID = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_STATES = {"draft", "active", "retired"}


def _timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class ConfigValidationError(ValueError):
    """Raised when a configuration revision cannot be safely activated."""


@dataclass(frozen=True)
class ConfigRevision:
    """Immutable configuration snapshot captured by a run at creation time."""

    revision_id: str
    project_id: str
    version: int
    payload: Mapping[str, Any]
    created_at: str
    state: str = "draft"

    def __post_init__(self) -> None:
        validate_revision(
            revision_id=self.revision_id,
            project_id=self.project_id,
            version=self.version,
            payload=self.payload,
            state=self.state,
        )

    def safe_dict(self) -> dict[str, Any]:
        """Return an operator-safe representation without secret values."""

        return {
            "revision_id": self.revision_id,
            "project_id": self.project_id,
            "version": self.version,
            "payload": redact(dict(self.payload)),
            "created_at": self.created_at,
            "state": self.state,
        }


def validate_revision(
    *,
    revision_id: str,
    project_id: str,
    version: int,
    payload: Mapping[str, Any],
    state: str = "draft",
) -> None:
    """Validate a revision before it is stored or activated.

    Configurations are data, not executable code.  Values must be JSON
    serializable; credentials may be represented only by references and are
    always redacted when exposed through operator APIs.
    """

    if not isinstance(revision_id, str) or not _REVISION_ID.fullmatch(revision_id):
        raise ConfigValidationError("revision_id must match [a-z][a-z0-9_-]{1,63}")
    if not isinstance(project_id, str) or not project_id.strip():
        raise ConfigValidationError("project_id must be a non-empty string")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ConfigValidationError("version must be a positive integer")
    if state not in _STATES:
        raise ConfigValidationError(f"unsupported configuration state: {state}")
    if not isinstance(payload, Mapping):
        raise ConfigValidationError("payload must be a mapping")
    try:
        json.dumps(dict(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    except (TypeError, ValueError) as error:
        raise ConfigValidationError("payload must be JSON serializable") from error


class ConfigRegistry:
    """In-memory registry used by the vertical slice and deterministic tests.

    The registry deliberately exposes commands rather than a mutable mapping.
    This keeps activation and rollback policy-gated and makes replacing it with
    durable storage a compatible implementation detail.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._revisions: dict[tuple[str, str], ConfigRevision] = {}
        self._active: dict[str, str] = {}

    def create_revision(
        self,
        *,
        project_id: str,
        revision_id: str,
        version: int,
        payload: Mapping[str, Any],
    ) -> ConfigRevision:
        validate_revision(
            revision_id=revision_id,
            project_id=project_id,
            version=version,
            payload=payload,
        )
        revision = ConfigRevision(
            revision_id=revision_id,
            project_id=project_id,
            version=version,
            payload=dict(payload),
            created_at=_timestamp(),
        )
        with self._lock:
            key = (project_id, revision_id)
            if key in self._revisions:
                raise ConfigValidationError("revision_id already exists in project")
            if any(
                item.project_id == project_id and item.version == version
                for item in self._revisions.values()
            ):
                raise ConfigValidationError("version already exists in project")
            self._revisions[key] = revision
        return revision

    def get(self, project_id: str, revision_id: str) -> ConfigRevision | None:
        with self._lock:
            return self._revisions.get((project_id, revision_id))

    def list_revisions(self, project_id: str) -> tuple[ConfigRevision, ...]:
        with self._lock:
            values = [
                revision for revision in self._revisions.values() if revision.project_id == project_id
            ]
        return tuple(sorted(values, key=lambda item: (item.version, item.revision_id)))

    def active(self, project_id: str) -> ConfigRevision | None:
        with self._lock:
            revision_id = self._active.get(project_id)
            return self._revisions.get((project_id, revision_id)) if revision_id else None

    def activate(self, project_id: str, revision_id: str) -> ConfigRevision:
        """Activate a validated revision and retire the previous one atomically."""

        with self._lock:
            revision = self._revisions.get((project_id, revision_id))
            if revision is None:
                raise ConfigValidationError("configuration revision was not found")
            validate_revision(
                revision_id=revision.revision_id,
                project_id=revision.project_id,
                version=revision.version,
                payload=revision.payload,
                state="active",
            )
            previous_id = self._active.get(project_id)
            if previous_id and previous_id != revision_id:
                previous = self._revisions[(project_id, previous_id)]
                self._revisions[(project_id, previous_id)] = ConfigRevision(
                    **{**previous.__dict__, "state": "retired"}
                )
            active = ConfigRevision(**{**revision.__dict__, "state": "active"})
            self._revisions[(project_id, revision_id)] = active
            self._active[project_id] = revision_id
            return active

    def rollback(self, project_id: str, revision_id: str) -> ConfigRevision:
        """Move the active pointer to a prior revision after validation."""

        target = self.get(project_id, revision_id)
        if target is None:
            raise ConfigValidationError("rollback target was not found")
        return self.activate(project_id, revision_id)
