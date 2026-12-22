"""Optional, explicit, project-bound read DTOs. Nothing is imported on the default path."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from mandor.dashboard.snapshot import SealedSnapshot, Unavailable
from mandor.project_access import ProjectAccessController, Role


@dataclass(frozen=True)
class Attachments:
    plugin_state: Path | None = None
    specify_state: Path | None = None

    plugin: SealedSnapshot | None = field(init=False, repr=False)
    preview: SealedSnapshot | None = field(init=False, repr=False)

    def __post_init__(self):
        for name, configured in (("plugin", self.plugin_state), ("preview", self.specify_state)):
            try:
                snapshot = SealedSnapshot(configured) if configured is not None else None
            except Unavailable:
                snapshot = None
            object.__setattr__(self, name, snapshot)

    def _context(self, project: str, role: Role):
        from mandor.plugins import PluginPrincipal, PluginRegistry

        if self.plugin is None:
            raise Unavailable
        self.plugin.check()
        bound = ProjectAccessController()
        bound.register_project(project)
        principal = PluginPrincipal(project_id=project, actor_id="local-dashboard", role=role)
        return bound, principal, PluginRegistry(self.plugin.path, access=bound, read_only=True)

    def plugins(self, project: str, role: Role) -> dict:
        # Unattached, unreadable and confirmed-empty are different states.
        if self.plugin_state is None:
            return {"state": "not_attached", "items": []}
        try:
            if self.plugin is None:
                raise Unavailable
            _, principal, registry = self._context(project, role)
            with self.plugin.reading(), registry as opened:
                bindings = opened.list(principal, project)
                if len(bindings) > 128:
                    return {"state": "unavailable", "items": []}
                items = []
                for binding in bindings:
                    d = binding.safe_dict()
                    if (
                        d.get("project_id") != project
                        or type(d.get("enabled")) is not bool
                        or type(d.get("installed")) is not bool
                        or d["installed"] is not True
                        or type(d.get("revision")) is not int
                        or not 0 <= d["revision"] <= 1_000_000_000
                    ):
                        return {"state": "unavailable", "items": []}
                    # Identity strings and configuration from arbitrary manifests
                    # are not public labels. Show a closed set of trusted built-ins.
                    name = d.get("id")
                    items.append(
                        {
                            "name": name
                            if name in ("fake-tracker", "orca", "specify")
                            else "other",
                            "enabled": d["enabled"],
                            "revision": d["revision"],
                        }
                    )
                return {"state": "connected", "items": items}
        except Exception:  # noqa: BLE001 - do not disclose store/permission details
            return {"state": "unavailable", "items": []}

    def specify(self, project: str, role: Role, run_id: str) -> dict:
        if self.specify_state is None or self.plugin_state is None:
            return {"state": "not_attached"}
        try:
            from mandor.specify.runtime import SpecifyWorkflows

            if self.plugin is None or self.preview is None:
                raise Unavailable
            access, principal, registry = self._context(project, role)
            with (
                self.plugin.reading(),
                self.preview.reading(),
                registry as plugins,
                SpecifyWorkflows(
                    self.preview.path, registry=plugins, access=access, read_only=True
                ) as workflows,
            ):
                value = workflows.status(principal, project, run_id)
                safe_states = ("PAUSED", "COMPLETED", "REJECTED", "FAILED")
                if (
                    value.get("project_id") != project
                    or value.get("run_id") != run_id
                    or value.get("state") not in safe_states
                    or value.get("evidence") != "synthetic-only"
                    or value.get("release_decision") != "HOLD"
                    or value.get("publish_authorized") is not False
                ):
                    return {"state": "unavailable"}
                steps = value.get("steps")
                if not isinstance(steps, (list, tuple)) or len(steps) > 128:
                    return {"state": "unavailable"}
                safe_steps = {
                    "PENDING",
                    "SIMULATED",
                    "PAUSED",
                    "APPROVED",
                    "REJECTED",
                    "FAILED",
                    "PASSED",
                    "SKIPPED",
                    "NOT_RUN",
                }
                if not all(isinstance(s, dict) and s.get("state") in safe_steps for s in steps):
                    return {"state": "unavailable"}
                # No raw run/project/step IDs, action text, manifests or payload.
                return {
                    "state": "observed",
                    "run_state": value["state"],
                    "steps": [s["state"] for s in steps],
                    "evidence": "synthetic_only",
                }
        except Exception:  # noqa: BLE001 - absent/denied/mismatched never become a successful simulation
            return {"state": "unavailable"}
