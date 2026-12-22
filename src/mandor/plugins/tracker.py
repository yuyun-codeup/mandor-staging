"""A real isolated use of the bundled fake tracker. No external target is accepted."""

from __future__ import annotations

from .models import PluginPrincipal
from .registry import PluginRegistry


def query_fake_tracker(
    registry: PluginRegistry,
    principal: PluginPrincipal,
    project_id: str,
) -> dict[str, object]:
    binding = registry.require(principal, project_id, "fake-tracker", "query")
    # Load and create only this reviewed builtin after checking scope and current binding.
    from mandor.adapters import FakeTracker

    tracker = FakeTracker()
    if dict(binding.config)["fixture_ref"] == "fixture://tracker/ready":
        tracker.create_task("demo-task", "Example task")
    return {
        "id": "fake-tracker",
        "capability": "query",
        "revision": binding.revision,
        "project_id": project_id,
        "source": "local_fixture",
        "tasks": [{"task_id": task.task_id, "state": task.state} for task in tracker.list_tasks()],
    }
