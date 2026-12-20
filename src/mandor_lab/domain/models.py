"""Typed canonical aggregates for the foundation slice."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .states import (
    AttemptState,
    GateState,
    PublishState,
    RunState,
    StepState,
    TaskState,
)


@dataclass(frozen=True)
class Task:
    task_id: str
    project_id: str
    title: str
    state: TaskState = TaskState.READY
    version: int = 1
    labels: tuple[str, ...] = ()
    areas: tuple[str, ...] = ()
    acceptance: tuple[str, ...] = ()
    external_refs: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class Run:
    run_id: str
    project_id: str
    task_id: str
    workflow_id: str
    workflow_version: str
    engine_id: str
    engine_version: str
    config_revision_id: str
    state: RunState = RunState.PENDING
    version: int = 1


@dataclass(frozen=True)
class Step:
    step_id: str
    run_id: str
    kind: str
    role: str
    state: StepState = StepState.PENDING
    requirements: tuple[str, ...] = ()
    input_refs: tuple[str, ...] = ()
    output_contract: tuple[str, ...] = ()


@dataclass(frozen=True)
class Attempt:
    attempt_id: str
    run_id: str
    step_id: str
    runner_id: str
    actor_id: str
    idempotency_key: str
    state: AttemptState = AttemptState.PENDING
    lease_id: str | None = None
    fencing_token: int = 0
    external_handle: str | None = None
    version: int = 1


@dataclass(frozen=True)
class Gate:
    gate_id: str
    run_id: str
    step_id: str
    kind: str
    required_role: str
    state: GateState = GateState.WAITING
    reviewer_actor_id: str | None = None
    required_artifacts: tuple[str, ...] = ()


@dataclass(frozen=True)
class PublishOperation:
    publish_operation_id: str
    task_id: str
    reviewed_head: str
    target_repository_role: str
    target_ref: str
    strategy: str
    policy_revision: str
    state: PublishState = PublishState.QUEUED
    observed_target_head: str | None = None


@dataclass(frozen=True)
class AuditRecord:
    audit_id: str
    project_id: str
    action: str
    actor_id: str
    occurred_at: datetime
    payload: dict[str, Any] = field(default_factory=dict)
