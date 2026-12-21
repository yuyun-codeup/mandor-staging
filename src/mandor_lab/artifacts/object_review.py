"""Verify finalized fake object evidence at the existing local review boundary."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from mandor_lab.artifacts.rehearsal import FixtureManifestEntry, read_object_fixture
from mandor_lab.config import ConfigRevision
from mandor_lab.object_storage import (
    ArtifactIntegrityError,
    ArtifactNotFound,
    ArtifactStateError,
    ArtifactStoreError,
    FakeObjectStorage,
)
from mandor_lab.review_evidence import FixtureReviewScope, ReviewBindingError, read_review_binding
from mandor_lab.storage.sqlite import SQLiteStore


@dataclass(frozen=True)
class ObjectReviewDecision:
    verified: bool
    reason_code: str

    def safe_dict(self) -> dict[str, bool | str]:
        return {
            "verified": self.verified,
            "reason_code": self.reason_code,
            "publish_authorized": False,
        }


def verify_object_review(
    store: SQLiteStore,
    source: FakeObjectStorage,
    *,
    scope: FixtureReviewScope,
    config: ConfigRevision,
    manifest: FixtureManifestEntry,
    expected_reviewed_head: str,
) -> ObjectReviewDecision:
    """Check only. Never synthesize approval, persist a change or return artifact bytes."""
    if type(source) is not FakeObjectStorage:
        return ObjectReviewDecision(False, "fixture_backend_required")
    if scope.project_id != config.project_id or scope.project_id != manifest.project_id:
        return ObjectReviewDecision(False, "scope_mismatch")
    if config.state != "active" or config.payload.get("artifact_review") != {"backend": "fake-object"}:
        return ObjectReviewDecision(False, "config_mismatch")
    ref = manifest.artifact
    try:
        with store.transaction() as con:
            binding = read_review_binding(con, scope)
            if (
                binding.backend != "fake-object" or config.revision_id != binding.policy_revision
                or config.revision_id != binding.config_revision_id
            ):
                return ObjectReviewDecision(False, "config_mismatch")
            if (
                binding.reviewed_head != expected_reviewed_head
                or (binding.digest, binding.uri, binding.size_bytes, binding.media_type)
                != (ref.digest, ref.uri, ref.size_bytes, ref.media_type)
                or ref.producer_attempt_id != scope.attempt_id
            ):
                return ObjectReviewDecision(False, "review_binding_mismatch")
            read_object_fixture(scope.project_id, source, manifest)
    except ReviewBindingError:
        return ObjectReviewDecision(False, "review_binding_mismatch")
    except (ArtifactNotFound, ArtifactStateError):
        return ObjectReviewDecision(False, "missing_or_unfinalized")
    except ArtifactIntegrityError:
        return ObjectReviewDecision(False, "artifact_integrity_failed")
    except (ArtifactStoreError, OSError):
        return ObjectReviewDecision(False, "object_store_unavailable")
    except sqlite3.Error:
        return ObjectReviewDecision(False, "review_store_unavailable")
    except Exception:  # noqa: BLE001 - fail closed without backend details
        return ObjectReviewDecision(False, "verification_unavailable")
    return ObjectReviewDecision(True, "verified")
