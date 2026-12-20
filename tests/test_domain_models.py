import pytest

from mandor_lab.domain.ids import new_id
from mandor_lab.domain.models import Attempt, Run, Task
from mandor_lab.domain.states import AttemptState, RunState, TaskState


def test_models_default_to_safe_initial_states() -> None:
    task = Task(task_id="task_1", project_id="project_1", title="Example")
    run = Run(
        run_id="run_1",
        project_id="project_1",
        task_id=task.task_id,
        workflow_id="standard",
        workflow_version="1.0.0",
        engine_id="builtin",
        engine_version="1.0.0",
        config_revision_id="config_1",
    )
    attempt = Attempt(
        attempt_id="attempt_1",
        run_id=run.run_id,
        step_id="implement",
        runner_id="fake-runner",
        actor_id="worker_1",
        idempotency_key="attempt:run_1:implement:1",
    )

    assert task.state is TaskState.READY
    assert run.state is RunState.PENDING
    assert attempt.state is AttemptState.PENDING
    assert attempt.fencing_token == 0


def test_new_id_returns_opaque_prefixed_identifier() -> None:
    identifier = new_id("task")
    assert identifier.startswith("task_")
    assert len(identifier) > len("task_")
