from dataclasses import replace

import pytest

from mandor_lab.config import ConfigRegistry
from mandor_lab.config_topology import ConfigTopologySnapshot
from mandor_lab.repo_topology import RepositoryPin, RepositoryRole, ReviewedTopology, TopologyDrift

APP = {"key": "app", "role": "primary", "ref": "refs/heads/main", "head": "a" * 40}
LIB = {"key": "lib", "role": "dependency", "ref": "refs/tags/v1", "head": "b" * 40}


def draft(registry, rows, *, project="alpha", revision="rev-one", version=1):
    return registry.create_revision(
        project_id=project, revision_id=revision, version=version,
        payload={"repository_topology_v1": rows},
    )


def observed():
    return ReviewedTopology("alpha", "rev-one", (
        RepositoryPin("app", RepositoryRole.PRIMARY, "refs/heads/main", "a" * 40),
        RepositoryPin("lib", RepositoryRole.DEPENDENCY, "refs/tags/v1", "b" * 40),
    ))


def test_active_revision_pins_and_independent_observation_are_required():
    registry = ConfigRegistry()
    draft(registry, [APP.copy(), LIB.copy()])
    with pytest.raises(TopologyDrift, match="no_active_topology_revision"):
        ConfigTopologySnapshot.capture(registry, "alpha")
    registry.activate("alpha", "rev-one")
    capture = ConfigTopologySnapshot.capture(registry, "alpha")
    snapshot = observed()
    assert capture.plan_reads(registry, snapshot) == snapshot.repositories

    changed = replace(snapshot.repositories[1], head="c" * 40)
    with pytest.raises(TopologyDrift, match="repository_topology_drift"):
        capture.plan_reads(registry, replace(snapshot, repositories=(snapshot.repositories[0], changed)))
    with pytest.raises(TopologyDrift, match="scope_or_revision_drift"):
        capture.plan_reads(registry, replace(snapshot, project="beta"))


def test_new_revision_with_same_pins_blocks_until_matching_rollback():
    registry = ConfigRegistry()
    draft(registry, [APP.copy(), LIB.copy()])
    registry.activate("alpha", "rev-one")
    capture = ConfigTopologySnapshot.capture(registry, "alpha")
    draft(registry, [APP.copy(), LIB.copy()], revision="rev-two", version=2)
    registry.activate("alpha", "rev-two")
    with pytest.raises(TopologyDrift, match="topology_config_version_drift"):
        capture.plan_reads(registry, observed())
    registry.rollback("alpha", "rev-one")
    assert capture.plan_reads(registry, observed()) == observed().repositories


def test_capture_does_not_alias_mutable_payload_or_accept_changed_declaration():
    registry = ConfigRegistry()
    pins = [APP.copy(), LIB.copy()]
    draft(registry, pins)
    registry.activate("alpha", "rev-one")
    capture = ConfigTopologySnapshot.capture(registry, "alpha")
    pins[1]["head"] = "c" * 40
    assert capture.topology.repositories == observed().repositories
    # Emulate reloaded config carrying the old identifiers but a different declaration.
    reloaded = ConfigRegistry()
    draft(reloaded, pins)
    reloaded.activate("alpha", "rev-one")
    with pytest.raises(TopologyDrift, match="repository_topology_drift"):
        capture.plan_reads(reloaded, observed())


@pytest.mark.parametrize("rows", [
    None,
    [{"key": "app", "role": "primary"}],
    [{**APP, "write": True}],
    [{**APP, "role": "unsupported"}],
    [LIB],
])
def test_invalid_active_topology_never_yields_a_read_plan(rows):
    registry = ConfigRegistry()
    draft(registry, rows)
    registry.activate("alpha", "rev-one")
    with pytest.raises(TypeError if rows is None else ValueError):
        ConfigTopologySnapshot.capture(registry, "alpha")
