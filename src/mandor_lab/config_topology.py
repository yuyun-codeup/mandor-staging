"""Read-only association of a synthetic topology review with a config revision."""

from __future__ import annotations

from dataclasses import dataclass

from mandor_lab.config import ConfigRegistry, ConfigRevision
from mandor_lab.repo_topology import RepositoryPin, RepositoryRole, ReviewedTopology, TopologyDrift


def _declared_topology(revision: ConfigRevision) -> ReviewedTopology:
    """Decode the opt-in repository_topology_v1 config field, never the whole payload."""
    rows = revision.payload.get("repository_topology_v1")
    if not isinstance(rows, list):
        raise ValueError("missing_or_invalid_topology_v1")
    pins = []
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {"key", "role", "ref", "head"}:
            raise ValueError("invalid_topology_pin_fields")
        try:
            role = RepositoryRole(row["role"])
        except (ValueError, TypeError):
            raise ValueError("invalid_repository_role") from None
        pins.append(RepositoryPin(row["key"], role, row["ref"], row["head"]))
    return ReviewedTopology(revision.project_id, revision.revision_id, tuple(pins))


@dataclass(frozen=True, slots=True)
class ConfigTopologySnapshot:
    """A captured plan input, not an approval, lease, or permission to publish."""

    version: int
    topology: ReviewedTopology

    @classmethod
    def capture(cls, registry: ConfigRegistry, project_id: str) -> ConfigTopologySnapshot:
        revision = registry.active(project_id)
        if revision is None:
            raise TopologyDrift("no_active_topology_revision")
        return cls(revision.version, _declared_topology(revision))

    def plan_reads(
        self, registry: ConfigRegistry, observed: ReviewedTopology
    ) -> tuple[RepositoryPin, ...]:
        """Require active configuration *and* independently supplied observed pins to match."""
        current = self.capture(registry, self.topology.project)
        if current.version != self.version:
            raise TopologyDrift("topology_config_version_drift")
        self.topology.plan_reads(current.topology)
        return self.topology.plan_reads(observed)
