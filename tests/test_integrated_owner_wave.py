"""Cross-feature owner checks for the completed local/fake Mandor wave."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mandor.atomic_publish import (
    CommitOutcome,
    PublishAction,
    PublishPhase,
    PublishPlan,
    PublishStep,
    simulate,
)
from mandor.object_storage import ArtifactNotFound, ArtifactRetentionError, FakeObjectStorage
from mandor.policy_gate import Action, GateRequest, GateStatus, Policy, PolicyEvaluator, Reason
from mandor.project_access import (
    AccessDeniedError,
    DurableProjectAccessController,
    ProjectPolicy,
    Role,
)
from mandor.queue_capacity import CapacityReason, QueueCapacityLimits, QueueCapacityPolicy
from mandor.repo_topology import RepositoryPin, RepositoryRole, ReviewedTopology
from mandor.scale_decision import ScaleDecision, ScaleDecisionEvaluator, ScaleWindow


NOW = datetime(2026, 1, 1, tzinfo=UTC)
HEAD = "a" * 40
TARGET = "b" * 40


def _topology() -> tuple[ReviewedTopology, PublishPlan]:
    primary = RepositoryPin(
        "fixture-app", RepositoryRole.PRIMARY, "refs/fixture/app", HEAD
    )
    dependency = RepositoryPin(
        "fixture-lib", RepositoryRole.DEPENDENCY, "refs/fixture/lib", "c" * 40
    )
    topology = ReviewedTopology("fixture-project", "fixture-v1", (primary, dependency))
    plan = PublishPlan(
        topology,
        (PublishStep(primary.key, primary.head, TARGET),),
    )
    return topology, plan


def test_integrated_owner_wave_preserves_safe_boundaries(tmp_path):
    """The product path stays synthetic-only and never authorizes publish."""
    with DurableProjectAccessController(tmp_path / "access.sqlite") as access:
        access.register_project(
            "fixture-project",
            ProjectPolicy(max_concurrency=2, max_queue_depth=2),
            owner_actor_id="fixture-owner",
        )
        access.grant_role("fixture-project", "fixture-worker", Role.WORKER)
        assert access.authorize(
            "fixture-project", actor_id="fixture-worker", action="run"
        ) is Role.WORKER
        assert access.reserve(
            "fixture-project", "concurrency", actor_id="fixture-worker"
        ) == 1

    topology, plan = _topology()
    report = simulate(
        plan,
        topology,
        (
            __import__("mandor.atomic_publish", fromlist=["PublishEvent"]).PublishEvent(
                PublishAction.COMMIT,
                topology,
                1,
                CommitOutcome.APPLIED,
            ),
        ),
    )
    safe = report.safe_dict()
    assert report.phase is PublishPhase.SUCCEEDED
    assert safe["evidence_class"] == "synthetic-only"
    assert safe["publish_authorized"] is False
    assert safe["external_effects"] is False
    assert safe["provider_invoked"] is False

    policy = Policy(
        project_id="fixture-project",
        repository_id="fixture-app",
        strategy=Action.PUBLISH.value,
    )
    decision = PolicyEvaluator().evaluate(
        GateRequest(
            request_id="fixture-request",
            action=Action.PUBLISH,
            policy=policy,
            reviewed_head=HEAD,
            observed_head=HEAD,
            reviewed_target=TARGET,
            observed_target=TARGET,
            as_of=NOW.isoformat(),
        )
    )
    assert decision.status is GateStatus.HOLD
    assert decision.reason is Reason.EMERGENCY_BRAKE


def test_integrated_owner_wave_projects_artifacts_queue_and_scale():
    """Retention, queue backpressure, and scale decisions compose safely."""
    storage = FakeObjectStorage(clock=lambda: NOW)
    handle = storage.put(
        "fixture-project",
        b"synthetic artifact",
        retention_until=NOW + timedelta(days=1),
        hold=True,
        metadata={"classification": "fixture"},
    )
    assert storage.get("fixture-project", handle.digest) == b"synthetic artifact"
    assert storage.eligible_for_deletion(now=NOW + timedelta(days=2)) == ()
    with pytest.raises(ArtifactRetentionError, match="legal hold"):
        storage.delete("fixture-project", handle.digest)

    queue = QueueCapacityPolicy(QueueCapacityLimits(max_depth=1, max_in_flight=1))
    accepted = queue.evaluate(
        "fixture-project", queue_depth=0, in_flight=0, requested=1
    )
    denied = queue.evaluate(
        "fixture-project", queue_depth=1, in_flight=0, requested=1
    )
    assert accepted.admitted and accepted.reason is CapacityReason.ACCEPTED
    assert not denied.admitted and denied.reason is CapacityReason.QUEUE_CAPACITY_EXCEEDED

    windows = (
        ScaleWindow("fixture-series", 0, 1000, 0, 10, 20),
        ScaleWindow("fixture-series", 1, 1000, 0, 12, 24),
    )
    scale = ScaleDecisionEvaluator().evaluate(windows)
    assert scale.decision is ScaleDecision.CONTINUE_SQLITE
    assert scale.safe_dict()["not_staging_evidence"] is True
    assert scale.safe_dict()["scale_authorized"] is False


def test_integrated_owner_wave_rejects_foreign_scope_and_drift(tmp_path):
    """Foreign IDs, repository drift, and insufficient evidence fail closed."""
    with DurableProjectAccessController(tmp_path / "access.sqlite") as access:
        access.register_project("fixture-project", owner_actor_id="fixture-owner")
        access.register_project("foreign-project", owner_actor_id="foreign-owner")
        with pytest.raises(AccessDeniedError, match="cross_project_denied"):
            access.authorize(
                "fixture-project",
                actor_id="fixture-owner",
                action="read",
                target_project_id="foreign-project",
            )

    storage = FakeObjectStorage(clock=lambda: NOW)
    handle = storage.put("fixture-project", b"private")
    with pytest.raises(ArtifactNotFound, match="artifact"):
        storage.get("foreign-project", handle.digest)

    topology, plan = _topology()
    drifted = ReviewedTopology(
        topology.project,
        topology.revision,
        (
            topology.repositories[0],
            RepositoryPin(
                "fixture-lib",
                RepositoryRole.DEPENDENCY,
                "refs/fixture/lib",
                "d" * 40,
            ),
        ),
    )
    event = __import__("mandor.atomic_publish", fromlist=["PublishEvent"]).PublishEvent(
        PublishAction.COMMIT,
        drifted,
        1,
        CommitOutcome.APPLIED,
    )
    report = simulate(plan, drifted, (event,))
    assert report.phase is PublishPhase.BLOCKED
    assert report.safe_dict()["publish_authorized"] is False

    held = ScaleDecisionEvaluator().evaluate(
        (ScaleWindow("fixture-series", 0, 1000, 0, 10, 20),)
    )
    assert held.decision is ScaleDecision.HOLD_MISSING_EVIDENCE
