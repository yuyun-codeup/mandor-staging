"""Check linked restore against actual disposable SQLite and CAS objects."""

import json
from dataclasses import replace

import pytest

from mandor_lab.storage import snapshot_artifact_restore as fixture
from mandor_lab.storage.backup import restore_database, verify_database
from mandor_lab.storage.sqlite import SQLiteStore


@pytest.fixture
def origin(tmp_path):
    root = tmp_path / "origin"
    with fixture._fixture(root) as (seal, inputs):
        yield seal, inputs


def _reseal(seal, inputs, data):
    wire = fixture._canonical(data)
    return replace(seal, manifest_sha256=fixture._hash(wire)), replace(inputs, manifest=wire)


def _blob(inputs, item):
    return inputs.artifacts._paths(item["digest"])[0]


def test_linked_restore_reads_each_project_artifact_from_source_and_target(origin, monkeypatch):
    seal, inputs = origin
    before = inputs.backup.read_bytes()
    artifact_inputs = {
        path: path.read_bytes()
        for path in inputs.artifacts._root.rglob("*")
        if path.is_file()
    }
    seen = []
    read = fixture.read_source_fixture

    def record(project, storage, entry):
        seen.append((project, storage is inputs.artifacts, entry.artifact.digest))
        return read(project, storage, entry)

    monkeypatch.setattr(fixture, "read_source_fixture", record)
    assert fixture._restore(inputs, seal) == {
        "required_artifacts_verified": 2,
        "required_bytes_verified": 54,
        "audit_records_verified": 2,
        "pending_outbox_verified": 2,
    }
    assert {item[0] for item in seen} == {seal.project_id}
    assert len(seen) == 4
    assert {x[2] for x in seen if x[1]} == {x[2] for x in seen if not x[1]}
    assert inputs.backup.read_bytes() == before
    assert {path: path.read_bytes() for path in artifact_inputs} == artifact_inputs


def test_valid_sqlite_with_same_schema_and_counts_is_not_the_origin_snapshot(origin, tmp_path):
    seal, inputs = origin
    original = verify_database(inputs.backup)
    with fixture._fixture(tmp_path / "alternate", label="Other physical snapshot") as (_, other):
        alternate = verify_database(other.backup)
        assert original.integrity_check == alternate.integrity_check == "ok"
        assert original.table_counts == alternate.table_counts
        assert original.schema_version == alternate.schema_version
        assert original.sha256 != alternate.sha256
        with pytest.raises(
            fixture.FixtureSnapshotError, match="^sqlite_snapshot_fingerprint_mismatch$",
        ):
            fixture._restore(replace(inputs, backup=other.backup), seal)


@pytest.mark.parametrize(
    "target,reason",
    [
        ("manifest_hash", "artifact_manifest_fingerprint_mismatch"),
        ("snapshot_link", "artifact_manifest_snapshot_mismatch"),
        ("scope", "artifact_scope_mismatch"),
        ("row_scope", "artifact_scope_mismatch"),
        ("foreign_artifact_source", "artifact_scope_mismatch"),
        ("wrong_ref", "restored_artifact_reference_mismatch"),
        ("metadata_only", "required_content_mode_missing"),
    ],
)
def test_manifest_scope_and_byte_binding_fail_closed(origin, target, reason):
    seal, inputs = origin
    data = json.loads(inputs.manifest)
    row = data["artifacts"][0]
    if target == "manifest_hash":
        data["artifacts"] = list(reversed(data["artifacts"]))
        inputs = replace(inputs, manifest=fixture._canonical(data))
    elif target == "foreign_artifact_source":
        inputs = replace(inputs, artifact_project=fixture._NEIGHBOR)
    else:
        if target == "snapshot_link":
            data["snapshot_sha256"] = "1" * 64
        elif target == "scope":
            data["project_id"] = fixture._NEIGHBOR
        elif target == "row_scope":
            row["project_id"] = fixture._NEIGHBOR
        elif target == "wrong_ref":
            row["size_bytes"] += 1
        else:
            row["mode"] = "metadata-only"
        seal, inputs = _reseal(seal, inputs, data)
    before = inputs.backup.read_bytes()
    with pytest.raises(fixture.FixtureSnapshotError, match=f"^{reason}$"):
        fixture._restore(inputs, seal)
    assert inputs.backup.read_bytes() == before


@pytest.mark.parametrize("damage", ["absent_content_sidecar_present", "same_size_wrong_digest"])
def test_required_artifact_must_have_original_bytes(origin, damage):
    seal, inputs = origin
    item = json.loads(inputs.manifest)["artifacts"][0]
    path = _blob(inputs, item)
    original_db = inputs.backup.read_bytes()
    if damage == "absent_content_sidecar_present":
        path.unlink()
        reason = "required_artifact_missing"
        assert inputs.artifacts.get_metadata(item["digest"]).size_bytes == item["size_bytes"]
    else:
        path.write_bytes(b"x" * item["size_bytes"])
        reason = "required_artifact_invalid"
    with pytest.raises(fixture.FixtureSnapshotError, match=f"^{reason}$"):
        fixture._restore(inputs, seal)
    assert inputs.backup.read_bytes() == original_db
    if damage == "absent_content_sidecar_present":
        assert not path.exists()
    else:
        assert path.read_bytes() == b"x" * item["size_bytes"]


def test_matching_write_receipt_cannot_hide_corrupt_destination(origin, monkeypatch):
    seal, inputs = origin
    put = fixture.LocalArtifactStore.put_bytes
    before = inputs.backup.read_bytes()

    def write_then_corrupt(store, *args, **kwargs):
        ref = put(store, *args, **kwargs)
        store._paths(ref.digest)[0].write_bytes(b"x" * ref.size_bytes)
        return ref

    monkeypatch.setattr(fixture.LocalArtifactStore, "put_bytes", write_then_corrupt)
    with pytest.raises(fixture.FixtureSnapshotError, match="^restored_artifact_bytes_invalid$"):
        fixture._restore(inputs, seal)
    assert inputs.backup.read_bytes() == before


@pytest.mark.parametrize(
    "alter,reason",
    [
        ("audit", "restored_audit_mismatch"),
        ("outbox", "restored_outbox_mismatch"),
        ("link", "restored_event_link_mismatch"),
    ],
)
def test_restored_audit_outbox_and_links_are_not_just_row_counts(origin, tmp_path, alter, reason):
    seal, inputs = origin
    alternate = tmp_path / "alternate.sqlite"
    restore_database(inputs.backup, alternate)
    manifest = json.loads(inputs.manifest)
    with SQLiteStore.open(alternate) as store, store.transaction(immediate=True) as connection:
        if alter == "audit":
            connection.execute(
                "UPDATE audit_records SET action = ? WHERE project_id = ?",
                ("fixture.wrong_action", seal.project_id),
            )
        elif alter == "outbox":
            connection.execute(
                "UPDATE outbox_events SET attempts = 1 WHERE project_id = ?", (seal.project_id,),
            )
        else:
            wrong_link = json.dumps({"artifact_id": "fixture-artifact-9", "digest": "1" * 64})
            connection.execute(
                "UPDATE outbox_events SET payload_json = ? WHERE project_id = ?",
                (wrong_link, seal.project_id),
            )
            _, _, outbox = fixture._scoped_rows(connection, seal.project_id)
            manifest["outbox_sha256"] = fixture._hash(fixture._canonical(outbox))
    alternate_sha = verify_database(alternate).sha256
    manifest["snapshot_sha256"] = alternate_sha
    # Verify inner binding checks even when the test supplies a correctly sealed bundle.
    seal, inputs = _reseal(
        replace(seal, sqlite_sha256=alternate_sha), replace(inputs, backup=alternate), manifest,
    )
    with pytest.raises(fixture.FixtureSnapshotError, match=f"^{reason}$"):
        fixture._restore(inputs, seal)


def test_rehearsal_does_not_claim_staging_or_echo_error(monkeypatch):
    def fail(*_):
        raise OSError("private-failure/path")

    monkeypatch.setattr(fixture, "_restore", fail)
    assert fixture.rehearse() == {
        "status": "fail", "reason": "fixture_snapshot_unavailable", "decision": "HOLD",
    }
