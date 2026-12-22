"""Trusted composition for one registered project; incoming records carry no authority."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from .contract import VERSION, OrcaError, Scope, doc, project_snapshot
from .local import Desktop, observe, read_file

if TYPE_CHECKING:
    from mandor.plugins import PluginPrincipal, PluginRegistry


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

    def _require(self) -> None:
        self._registry.require(self._principal, self._scope.project, "orca", "observe")
