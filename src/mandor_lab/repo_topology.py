"""Pure read planning for synthetic, provider-neutral repository topologies.

Repository and revision keys are local aliases, not locators or credentials.
Nothing here resolves refs, opens repositories, or grants write/publish authority.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

_ALIAS = re.compile(r"[a-z0-9][a-z0-9._-]{0,79}")
_HEAD = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")


def _alias(value: str) -> None:
    if not isinstance(value, str) or _ALIAS.fullmatch(value) is None:
        raise ValueError("invalid_topology_alias")


class RepositoryRole(Enum):
    PRIMARY = "primary"
    DEPENDENCY = "dependency"


class TopologyDrift(ValueError):
    """The observation differs from the reviewed topology; no plan is available."""


@dataclass(frozen=True, slots=True)
class RepositoryPin:
    key: str
    role: RepositoryRole
    ref: str
    head: str

    def __post_init__(self) -> None:
        _alias(self.key)
        if not isinstance(self.role, RepositoryRole):
            raise ValueError("invalid_repository_role")
        if (
            not isinstance(self.ref, str)
            or not self.ref
            or len(self.ref) > 255
            or not self.ref.isprintable()
            or any(char.isspace() for char in self.ref)
        ):
            raise ValueError("invalid_repository_ref")
        if not isinstance(self.head, str) or _HEAD.fullmatch(self.head) is None:
            raise ValueError("full_object_id_required")


@dataclass(frozen=True, slots=True)
class ReviewedTopology:
    project: str
    revision: str
    repositories: tuple[RepositoryPin, ...]

    def __post_init__(self) -> None:
        _alias(self.project)
        _alias(self.revision)
        if not isinstance(self.repositories, tuple) or not all(
            isinstance(item, RepositoryPin) for item in self.repositories
        ):
            raise ValueError("immutable_pins_required")
        if sum(pin.role is RepositoryRole.PRIMARY for pin in self.repositories) != 1:
            raise ValueError("one_primary_required")
        if len({pin.key for pin in self.repositories}) != len(self.repositories):
            raise ValueError("duplicate_repository")

    def plan_reads(self, observed: ReviewedTopology) -> tuple[RepositoryPin, ...]:
        """Return reviewed pins in declared order only if the *whole* set still matches."""
        if not isinstance(observed, ReviewedTopology):
            raise ValueError("invalid_topology_observation")
        if (self.project, self.revision) != (observed.project, observed.revision):
            raise TopologyDrift("topology_scope_or_revision_drift")
        if frozenset(self.repositories) != frozenset(observed.repositories):
            raise TopologyDrift("repository_topology_drift")
        return self.repositories
