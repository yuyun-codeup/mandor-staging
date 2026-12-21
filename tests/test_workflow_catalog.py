from __future__ import annotations

import pytest

from mandor_lab.workflows import (
    SpecKitAdapter,
    WorkflowCatalog,
    WorkflowDefinition,
    WorkflowRegistry,
    WorkflowValidationError,
)


def test_yaml_authoring_is_typed_and_rejects_unknown_fields() -> None:
    definition = WorkflowDefinition.from_yaml(
        """
        workflow_id: feature-preview
        version: "2"
        kind: feature
        steps:
          - plan
          - implement
          - test
        required_capabilities:
          - scm.read
        metadata:
          owner: platform
        """
    )

    assert definition.workflow_id == "feature-preview"
    assert definition.steps == ("plan", "implement", "test")
    assert definition.required_capabilities == ("scm.read",)
    with pytest.raises(WorkflowValidationError, match="unknown workflow field"):
        WorkflowDefinition.from_mapping(
            {"workflow_id": "bad", "version": "1", "steps": ["test"], "unsafe": True}
        )


def test_catalog_contains_safe_builtin_workflows() -> None:
    catalog = WorkflowCatalog()
    assert {definition.workflow_id for definition in catalog.list()} == {
        "standard",
        "feature",
        "bugfix",
        "release",
        "incident",
    }


def test_registry_binding_migration_and_run_snapshot_are_version_pinned() -> None:
    registry = WorkflowRegistry()
    registry.register(WorkflowDefinition("feature", "1", ("plan", "test"), kind="feature"))
    registry.register(WorkflowDefinition("feature", "2", ("plan", "test", "review"), kind="feature"))
    registry.bind("project-1", "feature", "1", config_revision_id="config-1")
    first = registry.snapshot_for_run("project-1")
    migrated = registry.migrate(
        "project-1", from_version="1", to_version="2", config_revision_id="config-2"
    )
    second = registry.snapshot_for_run("project-1")

    assert first.version == "1"
    assert first.steps == ("plan", "test")
    assert migrated.version == "2"
    assert second.version == "2"
    assert second.config_revision_id == "config-2"
    with pytest.raises(WorkflowValidationError, match="source version"):
        registry.migrate("project-1", from_version="1", to_version="2")


def test_spec_kit_adapter_maps_phases_and_can_be_unavailable() -> None:
    adapter = SpecKitAdapter()
    definition = adapter.adapt(
        {
            "name": "incident-response",
            "version": "3",
            "kind": "incident",
            "phases": [{"name": "triage"}, {"name": "recover"}],
        }
    )
    assert definition is not None
    assert definition.steps == ("triage", "recover")
    assert definition.spec_kit == "workflow"
    assert definition.safe_dict()["metadata"]["source"] == "spec-kit"
    assert SpecKitAdapter(available=False).adapt({"name": "ignored", "steps": ["test"]}) is None


def test_catalog_keeps_spec_kit_capability_optional() -> None:
    catalog = WorkflowCatalog(spec_kit_adapter=SpecKitAdapter(available=False))
    assert catalog.register_spec_kit({"name": "feature", "steps": ["test"]}) is None
    assert catalog.registry.resolve("feature", "1").kind == "feature"
