"""Read an explicitly selected sandbox observation as a frozen, non-authoritative DTO."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mandor.dashboard.model import Denied, Missing
from mandor.dashboard.snapshot import Unavailable
from mandor.project_access import Role


@dataclass(frozen=True)
class SandboxDesk:
    role: Role
    state: str
    reason: str
    attempt: int
    pin: str

    @classmethod
    def load(
        cls,
        config_path: Path,
        observation_path: Path,
        project: str,
        role: Role,
        run_id: int,
        attempt: int,
    ) -> SandboxDesk:
        # Disallow access before opening either file. The launcher is a trusted
        # local OS boundary; neither a report nor a browser selects the principal.
        if not isinstance(role, Role) or role not in (
            Role.OPERATOR,
            Role.AUDITOR,
            Role.PROJECT_ADMIN,
        ):
            raise Denied
        from mandor.sandbox_config import read_json, validate_config, validate_observation

        try:
            config = validate_config(read_json(config_path))
            if config["project_id"] != project:
                raise Denied
            report = validate_observation(read_json(observation_path))
            if (
                type(run_id) is not int
                or type(attempt) is not int
                or report["run_id"] != run_id
                or report["run_attempt"] != attempt
                or any(report[k] != v for k, v in config.items() if k != "schema")
            ):
                raise Denied
            return cls(role, report["state"], report["reason"], attempt, report["head_sha"][:12])
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            raise Unavailable from None

    def overview(self) -> dict:
        # No user-provided free text, paths, provider links or external IDs.
        return {
            "schema": 1,
            "mode": "sandbox_observation",
            "role": self.role.value,
            "state": self.state,
            "reason": self.reason,
            "attempt": self.attempt,
            "pin": self.pin,
            "publish_authorized": False,
            "release_authorized": False,
        }

    def records(self, *_args, **_kwargs):
        raise Missing
