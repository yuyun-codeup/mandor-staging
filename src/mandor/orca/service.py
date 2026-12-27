"""Trusted composition for one registered project; incoming records carry no authority."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from .contract import VERSION, OrcaError, Scope, doc, project_snapshot
from .local import Desktop, observe, read_file

if TYPE_CHECKING:
    from mandor.plugins import PluginBinding, PluginPrincipal, PluginRegistry

    from .handoff import Selection


class OrcaObserver:
    def __init__(
        self,
        registry: PluginRegistry,
        principal: PluginPrincipal,
        scope: Scope,
        *,
        desktop: Desktop | None = None,
    ) -> None:
        self._registry = registry
        self._principal = principal
        self._scope = scope
        self._desktop = desktop

    def doctor(self) -> dict[str, object]:
        self._require()
        if self._desktop is not None:
            self._desktop.check(self._scope)
        return {
            "schema": 1,
            "contract": VERSION,
            "plugin": "enabled",
            "launcher": "verified" if self._desktop else "not_configured",
            "runtime": "not_probed",
            "worktree_discovery": "snapshot_only",
            "publish_authorized": False,
        }

    def workspace_snapshot(self, path: Path) -> dict[str, object]:
        self._require()
        return project_snapshot(doc(read_file(path)), self._scope, now=int(time.time()))

    def local_status(self, *, allow_local_read: bool = False) -> dict[str, object]:
        self._require()
        if allow_local_read is not True:
            raise OrcaError("local_read_not_authorized")
        if self._desktop is None:
            raise OrcaError("desktop_not_configured")
        return observe(self._desktop, self._scope)

    def handoff(self, selected: Selection, *, allow_local_read: bool = False) -> dict[str, object]:
        """Observe this desktop and join one operator-captured review, not a provider attestation."""
        from .handoff import check_git, check_receipt

        initial = self._require().revision
        if allow_local_read is not True:
            raise OrcaError("local_read_not_authorized")
        if self._desktop is None:
            raise OrcaError("desktop_not_configured")
        artifact = check_receipt(self._scope, selected)
        check_git(self._scope, selected)
        desktop = self.local_status(allow_local_read=True)
        # Do not attach an observation to a Git checkout or plugin binding changed mid-probe.
        check_git(self._scope, selected)
        if self._require().revision != initial:
            raise OrcaError("plugin_revision_changed")
        return {
            "schema": 1, "source": "operator_orca_handoff", "desktop": desktop,
            "git_binding": "local_git_at_reviewed_commit", "commit_sha": self._scope.primary_head,
            "input_sha256": selected.source_sha256, "provider_profile": selected.provider,
            "provider_evidence": "operator_imported_receipt_and_matching_artifact",
            "artifact_sha256": artifact, "independently_attested_provider_call": False,
            "agent_invoked_by_orca": False, "session_discovery": "not_performed",
            "new_provider_calls": 0, "decision": "HOLD", "publish_authorized": False,
            "release_authorized": False,
        }

    def _require(self) -> PluginBinding:
        return self._registry.require(self._principal, self._scope.project, "orca", "observe")
