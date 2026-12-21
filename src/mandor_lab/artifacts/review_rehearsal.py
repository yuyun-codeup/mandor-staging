"""Owner-operated, read-only review evidence check using disposable fixtures."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mandor_lab.artifacts.local import LocalArtifactStore
from mandor_lab.artifacts.object_review import verify_object_review
from mandor_lab.artifacts.rehearsal import FixtureManifestEntry, migrate_fixture
from mandor_lab.config import ConfigRegistry
from mandor_lab.object_storage import ArtifactStoreError, FakeObjectStorage
from mandor_lab.owner_e2e import (
    _ATTEMPT,
    _PROJECT,
    _REVIEWED,
    _finish_attempt,
    _review,
    _review_scope,
    _schedule,
)
from mandor_lab.scheduler import FakeDispatcher
from mandor_lab.storage.sqlite import SQLiteStore


def _corrupt(content: bytes) -> bytes:
    return bytes([content[0] ^ 1]) + content[1:]


def _seed_review(store, local):
    """Prepare the already-approved, synthetic owner fixture through its original gate."""
    registry = ConfigRegistry()
    registry.create_revision(
        project_id=_PROJECT, revision_id="fixture-policy", version=1,
        payload={"artifact_review": {"backend": "fake-object"}},
    )
    config = registry.activate(_PROJECT, "fixture-policy")
    scheduler, _ = _schedule(store, config_revision_id=config.revision_id)
    dispatcher = FakeDispatcher()
    scheduler.dispatch_attempt(_ATTEMPT, dispatcher)
    output = _finish_attempt(scheduler, dispatcher)
    ref = local.put_bytes(output, producer_attempt_id=_ATTEMPT)
    _review(store, ref, backend="fake-object")
    return _review_scope(), config, FixtureManifestEntry(_PROJECT, ref)


def _snapshot(store):
    with store.transaction() as con:
        return tuple(con.iterdump())


def rehearse() -> dict[str, object]:
    with TemporaryDirectory(prefix="mandor-object-review-") as directory:
        path = Path(directory) / "fixture.sqlite"
        local = LocalArtifactStore(Path(directory) / "source")
        with SQLiteStore.open(path) as store:
            scope, config, manifest = _seed_review(store, local)
            original = _snapshot(store)
            source = FakeObjectStorage()
            migrate_fixture(scope.project_id, local, source, manifest)
            kwargs = {"scope": scope, "config": config, "manifest": manifest,
                      "expected_reviewed_head": _REVIEWED}
            before = verify_object_review(store, source, **kwargs)
        with SQLiteStore.open(path) as store:
            partial = FakeObjectStorage()
            ref = manifest.artifact
            upload = partial.begin_upload(
                scope.project_id, content_type=ref.media_type,
                metadata={"classification": ref.classification, "producer_attempt_id": ref.producer_attempt_id},
            )
            partial.write(upload, local.get_bytes(ref)[: max(1, ref.size_bytes // 2)])
            rebuilt = FakeObjectStorage()
            migrate_fixture(scope.project_id, local, rebuilt, manifest)
            normal_read = rebuilt.get
            results = {
                "verified_after_reopen": verify_object_review(store, rebuilt, **kwargs),
                "missing": verify_object_review(store, FakeObjectStorage(), **kwargs),
                "partial": verify_object_review(store, partial, **kwargs),
                "head_drift": verify_object_review(
                    store, rebuilt, **(kwargs | {"expected_reviewed_head": "fixture-other-head"})
                ),
            }
            # Fault injection is limited to this disposable concrete fake instance.
            with patch.object(rebuilt, "get", side_effect=lambda *args: _corrupt(normal_read(*args))):
                results["corrupt"] = verify_object_review(store, rebuilt, **kwargs)
            with patch.object(rebuilt, "get", side_effect=ArtifactStoreError("synthetic read outage")):
                results["outage"] = verify_object_review(store, rebuilt, **kwargs)
            changed = _snapshot(store) != original
    expected = {
        "verified_after_reopen": "verified", "missing": "missing_or_unfinalized",
        "partial": "missing_or_unfinalized", "corrupt": "artifact_integrity_failed",
        "outage": "object_store_unavailable", "head_drift": "review_binding_mismatch",
    }
    actual = {case: decision.reason_code for case, decision in results.items()}
    if (
        changed or not before.verified or actual != expected
        or any(decision.verified != (case == "verified_after_reopen") for case, decision in results.items())
    ):
        raise RuntimeError("object review fixture invariant failed")
    return {
        "schema_version": 1, "evidence": "synthetic-only", "cases": actual,
        "database_unchanged": True, "publish_authorized": False,
    }


def main() -> int:
    if sys.argv[1:]:
        print("This synthetic fixture takes no arguments.", file=sys.stderr)
        return 2
    try:
        report = rehearse()
    except Exception:  # noqa: BLE001 - only bounded evidence leaves the fixture
        print(json.dumps({"evidence": "synthetic-only", "error": "object_review_fixture_failed"}))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
