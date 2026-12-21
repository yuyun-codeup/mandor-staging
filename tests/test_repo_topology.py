"""Exercise the public read-plan entry point with synthetic repository pins."""

from dataclasses import FrozenInstanceError, replace

import pytest

from mandor_lab.repo_topology import RepositoryPin, RepositoryRole, ReviewedTopology, TopologyDrift

APP = RepositoryPin("app", RepositoryRole.PRIMARY, "refs/heads/main", "a" * 40)
LIB = RepositoryPin("lib", RepositoryRole.DEPENDENCY, "refs/tags/v1", "b" * 64)
EXTRA = replace(LIB, key="extra")
REVIEWED = ReviewedTopology("project-a", "revision-1", (APP, LIB))


def test_read_plan_accepts_same_snapshot_in_any_order_without_escalating_roles():
    observed = replace(REVIEWED, repositories=(LIB, APP))
    assert REVIEWED.plan_reads(observed) == (APP, LIB)
    assert REVIEWED.plan_reads(observed)[1].role is RepositoryRole.DEPENDENCY
    with pytest.raises(FrozenInstanceError):
        LIB.role = RepositoryRole.PRIMARY


def test_primary_without_dependencies_is_valid():
    standalone = replace(REVIEWED, repositories=(APP,))
    assert standalone.plan_reads(standalone) == (APP,)


@pytest.mark.parametrize(
    "pins, reason",
    [
        ((), "one_primary_required"),
        ((LIB,), "one_primary_required"),
        ((APP, replace(APP, key="second")), "one_primary_required"),
        ((APP, replace(LIB, key=APP.key)), "duplicate_repository"),
        ([APP, LIB], "immutable_pins_required"),
        ((APP, None), "immutable_pins_required"),
    ],
)
def test_inconsistent_configuration_is_rejected(pins, reason):
    with pytest.raises(ValueError, match=reason):
        replace(REVIEWED, repositories=pins)


@pytest.mark.parametrize(
    "changes",
    [
        {"project": "project-b"},
        {"revision": "revision-2"},
        {"repositories": (APP,)},
        {"repositories": (APP, LIB, EXTRA)},
        {"repositories": (replace(APP, head="c" * 40), LIB)},
        {"repositories": (APP, replace(LIB, head="c" * 64))},
        {"repositories": (APP, replace(LIB, ref="refs/tags/v2"))},
        {"repositories": (replace(APP, role=LIB.role), replace(LIB, role=APP.role))},
    ],
)
def test_drift_on_any_binding_blocks_the_entire_read_plan(changes):
    with pytest.raises(TopologyDrift):
        REVIEWED.plan_reads(replace(REVIEWED, **changes))
    assert REVIEWED.plan_reads(REVIEWED) == (APP, LIB)


@pytest.mark.parametrize("head", ["main", "abc1234", "A" * 40, "a" * 41, "a" * 64 + " "])
def test_pin_requires_a_full_canonical_object_id(head):
    with pytest.raises(ValueError, match="full_object_id_required"):
        replace(APP, head=head)


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"key": "repo with spaces"}, "invalid_topology_alias"),
        ({"ref": ""}, "invalid_repository_ref"),
        ({"ref": "line\nbreak"}, "invalid_repository_ref"),
    ],
)
def test_malformed_bindings_fail_before_planning(changes, reason):
    with pytest.raises(ValueError, match=reason):
        replace(APP, **changes)


def test_role_and_observation_must_be_typed():
    with pytest.raises(TypeError, match="invalid_repository_role"):
        replace(APP, role="writable")
    with pytest.raises(TypeError, match="invalid_topology_observation"):
        REVIEWED.plan_reads(None)
