"""Real local artifact and authoritative validator paths, without executing any workflow steps."""

import json
import os
from pathlib import Path

import pytest

from mandor.specify import SpecifyError, import_workflow
from mandor.specify.owner import checkpoints, validate_upstream

FLOW = Path(__file__).parent / "fixtures" / "specify" / "workflow.yml"


@pytest.fixture
def setup(tmp_path):
    flow = import_workflow(FLOW.read_bytes())
    store = tmp_path / "ledger"
    store.mkdir(mode=0o700)
    artifact = tmp_path / "artifact"
    artifact.write_bytes(b"actual local file\n")
    opts = {"project": "my-project", "run": "my-run", "revision": 3,
            "current_revision": lambda: 3, "ledger": store}
    return flow, opts, artifact


def test_checkpoint_real_content_order_rerun_and_scope(setup):
    flow, opts, artifact = setup
    with pytest.raises(SpecifyError, match="earlier_phase_missing"):
        checkpoints(flow, **opts, step="plan", artifact=artifact)
    assert not list(opts["ledger"].iterdir())
    first = checkpoints(flow, **opts, step="specify", artifact=artifact)
    assert first == checkpoints(flow, **opts)
    assert first == checkpoints(flow, **opts, step="specify", artifact=artifact)
    assert first["source"] == "operator_local_artifact"
    assert first["recorded"][0]["bytes"] == 18 and first["next_phase"] == "plan"
    assert str(artifact) not in json.dumps(first) and "actual local file" not in json.dumps(first)
    assert first["gates_approved"] == first["steps_executed"] == 0
    for delta in ({"project": "other"}, {"run": "other"}, {"revision": 8, "current_revision": lambda: 8}):
        with pytest.raises(SpecifyError, match="ledger_binding_mismatch"):
            checkpoints(flow, **{**opts, **delta})
    artifact.write_bytes(b"updated")
    with pytest.raises(SpecifyError, match="checkpoint_conflict"):
        checkpoints(flow, **opts, step="specify", artifact=artifact)
    for step in ("plan", "tasks", "implement"):
        final = checkpoints(flow, **opts, step=step, artifact=artifact)
    assert final["next_phase"] is None and len(final["recorded"]) == 4
    assert final["publish_authorized"] is final["release_authorized"] is False


@pytest.mark.parametrize("bad", ["symlink", "fifo", "zero", "oversize", "perms", "wrong-step", "revoked"])
def test_denied_input_creates_no_checkpoint(setup, bad):
    flow, opts, target = setup
    step = "specify"
    if bad == "symlink":
        artifact = target.with_name("link")
        artifact.symlink_to(target)
    else:
        artifact = target
    if bad == "fifo":
        artifact.unlink()
        os.mkfifo(artifact)
    elif bad == "zero":
        artifact.write_bytes(b"")
    elif bad == "oversize":
        with artifact.open("wb") as output:
            output.truncate(16 * 1024 * 1024 + 1)
    elif bad == "perms":
        opts["ledger"].chmod(0o755)
    elif bad == "wrong-step":
        step = "review-plan"
    elif bad == "revoked":
        opts["current_revision"] = lambda: 4
    with pytest.raises((OSError, SpecifyError)):
        checkpoints(flow, **opts, step=step, artifact=artifact)
    assert not list(opts["ledger"].iterdir())


def test_validator_refuses_other_doc_before_loading_upstream_and_requires_exact_pin(monkeypatch):
    from mandor.specify import owner

    flow = import_workflow(FLOW.read_bytes())
    data = json.loads(flow.export_json())
    data["workflow"]["name"] = "Another workflow"
    monkeypatch.setattr(owner, "distribution", lambda _: pytest.fail("upstream access attempted"))
    with pytest.raises(SpecifyError, match="upstream_fixture_not_pinned"):
        validate_upstream(import_workflow(json.dumps(data)))

    def missing(_):
        raise owner.PackageNotFoundError()

    monkeypatch.setattr(owner, "distribution", missing)
    with pytest.raises(SpecifyError, match="pinned_specify_required"):
        validate_upstream(flow)

def test_final_revision_change_cannot_leave_first_receipt_or_marker(setup):
    flow, opts, artifact = setup
    revisions = iter([3, 4])
    with pytest.raises(SpecifyError, match="binding_changed"):
        checkpoints(flow, **{**opts, "current_revision": lambda: next(revisions)},
                    step="specify", artifact=artifact)
    assert list(opts["ledger"].iterdir()) == []


def test_corrupt_later_row_cannot_leave_new_earlier_receipt(setup):
    flow, opts, artifact = setup
    damaged = opts["ledger"] / "phase-01.json"
    damaged.write_text("{}")
    with pytest.raises(SpecifyError, match="invalid_receipt"):
        checkpoints(flow, **opts, step="specify", artifact=artifact)
    assert list(opts["ledger"].iterdir()) == [damaged]
    assert damaged.read_text() == "{}"


def test_competing_first_receipts_never_mix_scopes(setup):
    from concurrent.futures import ThreadPoolExecutor

    flow, opts, artifact = setup

    def record(project):
        try:
            return checkpoints(flow, **{**opts, "project": project}, step="specify",
                               artifact=artifact)["project_id"]
        except SpecifyError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [p for p in pool.map(record, ["project-one", "project-two"]) if p]
    assert len(winners) == 1
    assert checkpoints(flow, **{**opts, "project": winners[0]})["recorded"][0]["step"] == "specify"
