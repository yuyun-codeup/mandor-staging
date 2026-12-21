import json
import subprocess
import sys
from dataclasses import replace

import pytest

from mandor_lab.adapters import FakePublisher, LocalScm
from mandor_lab.artifacts.local import LocalArtifactStore
from mandor_lab.artifacts.object_review import verify_object_review
from mandor_lab.artifacts.rehearsal import migrate_fixture
from mandor_lab.artifacts.review_rehearsal import _seed_review, _snapshot
from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.object_storage import ArtifactStoreError, FakeObjectStorage
from mandor_lab.owner_e2e import _REVIEWED, _publish_reviewed
from mandor_lab.storage.sqlite import SQLiteStore


@pytest.fixture
def review(tmp_path):
    local = LocalArtifactStore(tmp_path / "source")
    with SQLiteStore.open(tmp_path / "fixture.sqlite") as store:
        scope, config, manifest = _seed_review(store, local)
        source = FakeObjectStorage()
        migrate_fixture(scope.project_id, local, source, manifest)
        yield store, local, source, {
            "scope": scope, "config": config, "manifest": manifest, "expected_reviewed_head": _REVIEWED,
        }


def test_owner_command_reopens_and_reports_only_structured_fixture_outcomes():
    result = subprocess.run(
        [sys.executable, "-m", "mandor_lab.artifacts.review_rehearsal"],
        capture_output=True, text=True, check=True,
    )
    assert not result.stderr
    assert json.loads(result.stdout) == {
        "schema_version": 1, "evidence": "synthetic-only", "database_unchanged": True,
        "publish_authorized": False,
        "cases": {
            "verified_after_reopen": "verified", "missing": "missing_or_unfinalized",
            "partial": "missing_or_unfinalized", "corrupt": "artifact_integrity_failed",
            "outage": "object_store_unavailable", "head_drift": "review_binding_mismatch",
        },
    }


def test_verifying_object_evidence_never_enables_the_existing_local_publisher(review, monkeypatch):
    store, local, source, kwargs = review
    baseline, audit = _snapshot(store), source.audit()
    scm = LocalScm()
    scm.set_head("fixture", "fixture-ref", "fixture-base")

    def unexpected_publish(*args, **kwargs):
        pytest.fail("Evidence verification tried to publish")

    monkeypatch.setattr(FakePublisher, "publish", unexpected_publish)
    for _ in range(2):
        assert verify_object_review(store, source, **kwargs).safe_dict() == {
            "verified": True, "reason_code": "verified", "publish_authorized": False,
        }
    with pytest.raises(DomainError) as denied:
        _publish_reviewed(store, local, scm)
    assert denied.value.code is ErrorCode.POLICY_FAILED
    assert scm.current_head("fixture", "fixture-ref") == "fixture-base"
    assert _snapshot(store) == baseline and source.audit() == audit


@pytest.mark.parametrize("drift", ["scope", "policy", "run_config", "digest", "head", "gate", "duplicate_review_key"])
def test_review_or_config_drift_denies_before_any_object_read(review, monkeypatch, drift):
    store, _, source, kwargs = review
    scope = kwargs["scope"]
    if drift == "scope":
        kwargs["config"] = replace(kwargs["config"], project_id="other-fixture")
    elif drift == "policy":
        kwargs["config"] = replace(kwargs["config"], revision_id="other-policy")
    elif drift == "run_config":
        with store.transaction() as con:
            con.execute("UPDATE runs SET config_revision_id = 'other-policy' WHERE project_id = ?",
                        (scope.project_id,))
    elif drift == "gate":
        with store.transaction() as con:
            con.execute("UPDATE gates SET state = 'waiting' WHERE gate_id = ?", (scope.gate_id,))
    else:
        digest, head = kwargs["manifest"].artifact.digest, _REVIEWED
        with store.transaction() as con:
            if drift == "digest":
                digest = "1" * 64
                con.execute("UPDATE artifacts SET digest = ?, uri = ? WHERE artifact_id = ?",
                            (digest, f"artifact://sha256/{digest}", scope.artifact_id))
            elif drift == "head":
                head = "fixture-different-head"
                con.execute("UPDATE publish_operations SET reviewed_head = ? WHERE publish_operation_id = ?",
                            (head, scope.operation_id))
            payload = json.dumps({"artifact_digest": digest, "reviewed_head": head})
            if drift == "duplicate_review_key":
                payload = payload[:-1] + f', "reviewed_head": "{head}"' + "}"
            con.execute("UPDATE reviews SET payload_json = ? WHERE review_id = ?", (payload, scope.approval_id))

    def unexpected(*args, **kwargs):
        pytest.fail("Unbound evidence must not read storage")

    monkeypatch.setattr(source, "head", unexpected)
    before = _snapshot(store)
    reasons = {"scope": "scope_mismatch", "policy": "config_mismatch", "run_config": "config_mismatch"}
    assert verify_object_review(store, source, **kwargs).safe_dict() == {
        "verified": False, "reason_code": reasons.get(drift, "review_binding_mismatch"),
        "publish_authorized": False,
    }
    assert _snapshot(store) == before


def test_same_digest_in_another_project_is_not_a_valid_alternative(review):
    store, local, _, kwargs = review
    manifest = kwargs["manifest"]
    artifact = manifest.artifact
    other = FakeObjectStorage()
    other.put("other-fixture", local.get_bytes(artifact), expected_digest=artifact.digest,
              content_type=artifact.media_type)
    before = _snapshot(store)
    result = verify_object_review(store, other, **kwargs)
    assert not result.verified and result.reason_code == "missing_or_unfinalized"
    assert _snapshot(store) == before


@pytest.mark.parametrize("phase", ["head", "get"])
def test_backend_exception_never_enters_response_and_preserves_review(review, monkeypatch, phase):
    store, _, source, kwargs = review
    before = _snapshot(store)

    def fail(*args, **kwargs):
        raise ArtifactStoreError("private marker from failing synthetic backend")

    monkeypatch.setattr(source, phase, fail)
    assert verify_object_review(store, source, **kwargs).safe_dict() == {
        "verified": False, "reason_code": "object_store_unavailable", "publish_authorized": False,
    }
    assert _snapshot(store) == before


def test_metadata_mismatch_rejects_matching_content(review):
    store, local, _, kwargs = review
    artifact = kwargs["manifest"].artifact
    backend = FakeObjectStorage()
    backend.put(kwargs["scope"].project_id, local.get_bytes(artifact), expected_digest=artifact.digest,
                content_type=artifact.media_type,
                metadata={"classification": "wrong", "producer_attempt_id": artifact.producer_attempt_id})
    assert verify_object_review(store, backend, **kwargs).reason_code == "artifact_integrity_failed"


class _OtherTransportSpy:
    def __init__(self):
        self.calls = []

    def head(self, *args):
        self.calls.append(("head", args))
        raise AssertionError("Nonfixture transport must not be read")

    def get(self, *args):
        self.calls.append(("get", args))
        raise AssertionError("Nonfixture transport must not be read")


class _FakeSubclassSpy(_OtherTransportSpy, FakeObjectStorage):
    pass


@pytest.mark.parametrize("transport", [_OtherTransportSpy, _FakeSubclassSpy])
def test_nonfixture_transport_is_denied_without_calling_it(review, transport):
    store, _, _, kwargs = review
    spy = transport()
    before = _snapshot(store)
    assert verify_object_review(store, spy, **kwargs).safe_dict() == {
        "verified": False, "reason_code": "fixture_backend_required", "publish_authorized": False,
    }
    assert spy.calls == []
    assert _snapshot(store) == before
