"""An owner-invoked durable runner pilot, with synthetic state only."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.domain.states import AttemptState
from mandor_lab.github.wakeup import (
    HmacEnvelopeSigner,
    WakeupConflict,
    WakeupEnvelope,
    WakeupGuard,
    WakeupKind,
    WakeupReconciler,
)
from mandor_lab.observability import AuditLog
from mandor_lab.runners.contracts import (
    CallbackEvent,
    RunnerCapability,
    RunnerRequest,
    RunnerState,
    select_runner,
)
from mandor_lab.runners.managed import AmbiguousLaunch, ManagedProcessRunner
from mandor_lab.scheduler import (
    ExternalObservation,
    LaunchAmbiguous,
    LaunchReceipt,
    LaunchStatus,
    Scheduler,
)
from mandor_lab.storage import SQLiteStore

_REQUIRED = {RunnerCapability.LAUNCH, RunnerCapability.STATUS, RunnerCapability.CALLBACK}
_TERMINAL = {RunnerState.SUCCEEDED: LaunchStatus.SUCCEEDED, RunnerState.FAILED: LaunchStatus.FAILED}
_SIGNER = HmacEnvelopeSigner(b"public-test-input-for-mandor-runner-pilot")
_CLOCK = datetime(2030, 1, 1, tzinfo=UTC)  # Deterministic signing and verification time for the tape.
_RUNNER_ID = "managed-fixture"
_ACTOR = "fixture-owner"
_LEGACY_TASK_ID = "fixture-task"
_LEGACY_TASK_TITLE = "Synthetic owner task"
_LEGACY_REVISION = "default"


@dataclass(frozen=True)
class _Scope:
    project: str = "fixture-project"
    run: str = "fixture-run"
    step: str = "fixture-step"
    attempt: str = "fixture-attempt"
    key: str = "fixture-launch"
    pr: int = 1  # Not the number of a real pull request.


@dataclass(frozen=True)
class _SourcePin:
    """Sanitized recorded source identity bound to a disposable pilot run."""

    project_id: str
    task_id: str
    title_digest: str
    config_revision_id: str
    config_version: int
    repository_id: int
    repository_alias: str
    ref: str
    head: str
    issue_number: int

    def encoded(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))

    def runner_metadata(self) -> dict[str, str]:
        return {
            "fixture_project_id": self.project_id,
            "fixture_task_id": self.task_id,
            "fixture_config_revision": self.config_revision_id,
            "fixture_config_version": str(self.config_version),
            "fixture_repository_id": str(self.repository_id),
            "fixture_repository_alias": self.repository_alias,
            "fixture_ref": self.ref,
            "fixture_reviewed_head": self.head,
            "fixture_issue_number": str(self.issue_number),
        }


_SOURCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS fixture_runner_source_pins (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    source_json TEXT NOT NULL,
    PRIMARY KEY (project_id, run_id),
    FOREIGN KEY (project_id, run_id) REFERENCES runs(project_id, run_id)
)
"""


def _validate_source_pin(con, scope: _Scope, source_pin: _SourcePin | None) -> None:
    row = con.execute(
        """
        SELECT r.config_revision_id, r.task_id, t.title, p.source_json
        FROM runs AS r
        JOIN tasks AS t ON t.project_id = r.project_id AND t.task_id = r.task_id
        LEFT JOIN fixture_runner_source_pins AS p
          ON p.project_id = r.project_id AND p.run_id = r.run_id
        WHERE r.project_id = ? AND r.run_id = ?
        """,
        (scope.project, scope.run),
    ).fetchone()
    if source_pin is None:
        if (
            scope == _Scope() and row is not None and row["source_json"] is None
            and row["config_revision_id"] == _LEGACY_REVISION
            and row["task_id"] == _LEGACY_TASK_ID and row["title"] == _LEGACY_TASK_TITLE
        ):
            return
        raise DomainError(ErrorCode.CONFLICT, "Only the original fixture scope may have no source pin")
    if (
        row is None or scope.project != source_pin.project_id
        or scope.pr != source_pin.issue_number or row["source_json"] != source_pin.encoded()
        or row["config_revision_id"] != source_pin.config_revision_id
        or row["task_id"] != source_pin.task_id
        or sha256(row["title"].encode()).hexdigest() != source_pin.title_digest
    ):
        raise DomainError(ErrorCode.CONFLICT, "Fixture source pin does not match the bound run")


_SCHEMA = (
    _SOURCE_SCHEMA,
    """
    CREATE TABLE IF NOT EXISTS fixture_runner_acceptances (
        project_id TEXT NOT NULL,
        attempt_id TEXT NOT NULL,
        launch_key TEXT NOT NULL,
        external_handle TEXT NOT NULL,
        accepted_unknown INTEGER NOT NULL CHECK (accepted_unknown IN (0, 1)),
        completion_state TEXT CHECK (completion_state IN ('succeeded', 'failed')),
        PRIMARY KEY (project_id, attempt_id),
        UNIQUE (project_id, launch_key),
        UNIQUE (project_id, external_handle),
        FOREIGN KEY (project_id, attempt_id) REFERENCES attempts(project_id, attempt_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS fixture_runner_deliveries (
        project_id TEXT NOT NULL,
        attempt_id TEXT NOT NULL,
        delivery_id TEXT NOT NULL,
        nonce TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        outcome TEXT NOT NULL CHECK (outcome IN ('acknowledged', 'reconcile')),
        PRIMARY KEY (project_id, delivery_id),
        UNIQUE (project_id, nonce),
        FOREIGN KEY (project_id, attempt_id) REFERENCES attempts(project_id, attempt_id)
    )
    """,
)


class _RecordedDispatch:
    """Store synthetic acceptance independently from the scheduler's launch receipt."""

    def __init__(
        self, store: SQLiteStore, scope: _Scope, runner: ManagedProcessRunner, source_pin: _SourcePin | None
    ) -> None:
        self.store, self.scope, self.runner, self.source_pin = store, scope, runner, source_pin

    def launch(self, *, idempotency_key: str, attempt_id: str, runner_id: str) -> LaunchReceipt:
        if (idempotency_key, attempt_id, runner_id) != (self.scope.key, self.scope.attempt, _RUNNER_ID):
            raise DomainError(ErrorCode.FORBIDDEN, "Fixture dispatch scope does not match")
        with self.store.transaction(immediate=True) as con:
            row = self.acceptance(con)
            if row is not None:
                handle, ambiguous = row["external_handle"], bool(row["accepted_unknown"])
            else:
                request = RunnerRequest(
                    attempt_id, idempotency_key, ("fixture-no-exec",),
                    metadata=self.source_pin.runner_metadata() if self.source_pin is not None else {},
                )
                try:
                    result = self.runner.launch(request)
                    if result.attempt_id != attempt_id or result.state is not RunnerState.RUNNING:
                        raise LaunchAmbiguous("fixture receipt does not match a running process")
                    handle, ambiguous = result.external_handle, False
                except AmbiguousLaunch:
                    # Do not treat an unobserved acceptance as a receipt. The fake
                    # runner has no external effects; this tape is the durable fixture.
                    observed = self.runner.reconcile(attempt_id)
                    if observed is None or observed.state is not RunnerState.UNKNOWN:
                        raise
                    handle, ambiguous = observed.external_handle, True
                con.execute(
                    """
                    INSERT INTO fixture_runner_acceptances
                        (project_id, attempt_id, launch_key, external_handle, accepted_unknown)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (self.scope.project, attempt_id, idempotency_key, handle, ambiguous),
                )
        if ambiguous:
            raise LaunchAmbiguous("fixture acceptance is not confirmed to the caller")
        return LaunchReceipt(handle)

    def acceptance(self, con):
        _validate_source_pin(con, self.scope, self.source_pin)
        return con.execute(
            """
            SELECT external_handle, accepted_unknown, completion_state
            FROM fixture_runner_acceptances
            WHERE project_id = ? AND attempt_id = ? AND launch_key = ?
            """,
            (self.scope.project, self.scope.attempt, self.scope.key),
        ).fetchone()

    def observe(self, *, idempotency_key: str) -> ExternalObservation | None:
        if idempotency_key != self.scope.key:
            raise DomainError(ErrorCode.FORBIDDEN, "Fixture observation scope does not match")
        with self.store.transaction() as con:
            row = self.acceptance(con)
        if row is None:
            return None
        state = row["completion_state"]
        return ExternalObservation(
            row["external_handle"],
            _TERMINAL[RunnerState(state)] if state is not None
            else LaunchStatus.UNKNOWN if row["accepted_unknown"] else LaunchStatus.RUNNING,
        )


class _FixturePilot:
    def __init__(
        self, store: SQLiteStore, runner: ManagedProcessRunner, scope: _Scope = _Scope(), *,
        source_pin: _SourcePin | None = None,
    ):
        self.store, self.scope, self.source_pin = store, scope, source_pin
        select_runner(runner, _REQUIRED)
        if runner.manifest.runner_id != _RUNNER_ID:
            raise DomainError(ErrorCode.FORBIDDEN, "Fixture runner is not bound to pilot")
        self.dispatcher = _RecordedDispatch(store, scope, runner, source_pin)
        self.scheduler = Scheduler(store, owner_id=_ACTOR)
        with store.transaction() as con:
            for sql in _SCHEMA:
                con.execute(sql)
            _validate_source_pin(con, scope, source_pin)

    def schedule(self):
        with self.store.transaction() as con:
            _validate_source_pin(con, self.scope, self.source_pin)
        return self.scheduler.schedule_attempt(
            project_id=self.scope.project,
            run_id=self.scope.run,
            step_id=self.scope.step,
            runner_id=_RUNNER_ID,
            actor_id=_ACTOR,
            idempotency_key=self.scope.key,
            attempt_id=self.scope.attempt,
        )

    def _attempt(self):
        with self.store.transaction() as con:
            _validate_source_pin(con, self.scope, self.source_pin)
        row = self.store.fetch_one("attempts", self.scope.attempt)
        if (
            row is None
            or (row["project_id"], row["run_id"], row["step_id"], row["runner_id"],
                row["idempotency_key"]) != (
                self.scope.project, self.scope.run, self.scope.step, _RUNNER_ID, self.scope.key
            )
        ):
            raise DomainError(ErrorCode.NOT_FOUND, "Scoped fixture attempt does not exist")
        return row

    def dispatch(self) -> AttemptState:
        state = AttemptState(self._attempt()["state"])
        if state not in {AttemptState.PENDING, AttemptState.DISPATCHING}:
            return state  # No duplicate launch or implicit retry while UNKNOWN.
        result = self.scheduler.dispatch_attempt(self.scope.attempt, self.dispatcher)
        if result is AttemptState.DISPATCHED:
            observation = self.dispatcher.observe(idempotency_key=self.scope.key)
            if observation is not None and observation.status is LaunchStatus.RUNNING:
                return self.scheduler.apply_callback(
                    self.scope.attempt, external_handle=observation.external_handle,
                    status=LaunchStatus.RUNNING,
                )
        return result

    def receive(self, envelope: WakeupEnvelope, signature: str) -> str:
        self._attempt()
        # A new receiver validates each delivery. The durable ledger below, not a
        # fresh receiver's in-memory cache, makes replays safe across reopen.
        receiver = WakeupReconciler(WakeupGuard(_SIGNER))
        receiver.receive(
            envelope, signature, expected_project_id=self.scope.project,
            expected_pr_number=self.scope.pr, expected_attempt_id=self.scope.attempt, now=_CLOCK,
        )
        fingerprint = sha256(envelope.canonical_bytes()).hexdigest()
        with self.store.transaction(immediate=True) as con:
            existing = con.execute(
                """
                SELECT delivery_id, fingerprint FROM fixture_runner_deliveries
                WHERE project_id = ? AND (delivery_id = ? OR nonce = ?)
                """,
                (self.scope.project, envelope.delivery_id, envelope.nonce),
            ).fetchall()
            if existing:
                if len(existing) == 1 and tuple(existing[0]) == (envelope.delivery_id, fingerprint):
                    return "replayed"
                raise WakeupConflict("fixture delivery or nonce already binds different evidence")
            if envelope.kind is WakeupKind.WAKE_UP:
                if envelope.payload:
                    raise WakeupConflict("a fixture wake-up does not carry a result")
                decision = receiver.acknowledge(envelope.delivery_id)
            else:
                self._record_completion(con, envelope)
                decision = receiver.reconcile(envelope.delivery_id, "fixture terminal observation")
            con.execute(
                """
                INSERT INTO fixture_runner_deliveries
                    (project_id, attempt_id, delivery_id, nonce, fingerprint, outcome)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (self.scope.project, self.scope.attempt, envelope.delivery_id, envelope.nonce,
                 fingerprint, decision.outcome.value),
            )
            AuditLog().append(
                con, audit_id=f"fixture-received:{fingerprint}", project_id=self.scope.project,
                actor_id=_ACTOR, action=f"fixture.runner.{decision.outcome.value}", payload={},
            )
        return decision.outcome.value

    def _record_completion(self, con, envelope: WakeupEnvelope) -> None:
        if set(envelope.payload) != {"external_handle", "state"}:
            raise WakeupConflict("invalid fixture observation shape")
        try:
            event = CallbackEvent(
                attempt_id=envelope.attempt_id, external_handle=envelope.payload["external_handle"],
                state=RunnerState(envelope.payload["state"]), delivery_id=envelope.delivery_id,
                occurred_at=envelope.issued_at.isoformat(),
            )
        except (TypeError, ValueError):
            raise WakeupConflict("invalid fixture observation values") from None
        row = self.dispatcher.acceptance(con)
        if row is None or row["external_handle"] != event.external_handle:
            raise WakeupConflict("fixture completion does not match a recorded acceptance")
        if event.state not in _TERMINAL or row["completion_state"] not in {None, event.state.value}:
            raise WakeupConflict("fixture completion conflicts with process state")
        con.execute(
            """
            UPDATE fixture_runner_acceptances SET completion_state = ?
            WHERE project_id = ? AND attempt_id = ? AND completion_state IS NULL
            """,
            (event.state.value, self.scope.project, self.scope.attempt),
        )

    def reconcile(self) -> AttemptState:
        current = AttemptState(self._attempt()["state"])
        observation = self.dispatcher.observe(idempotency_key=self.scope.key)
        if observation is None or observation.status not in _TERMINAL.values():
            return current  # No terminal evidence, so ambiguity remains visible.
        if current is AttemptState.DISPATCHING:
            current = self.dispatch()
        if current in {AttemptState.UNKNOWN, AttemptState.RECONCILING}:
            current = self.scheduler.reconcile_attempt(self.scope.attempt, self.dispatcher)
        elif current in {AttemptState.DISPATCHED, AttemptState.RUNNING}:
            if current is AttemptState.DISPATCHED:
                self.scheduler.apply_callback(
                    self.scope.attempt, external_handle=observation.external_handle,
                    status=LaunchStatus.RUNNING,
                )
            current = self.scheduler.apply_callback(
                self.scope.attempt, external_handle=observation.external_handle,
                status=observation.status,
            )
        if current.value != observation.status.value:
            raise DomainError(ErrorCode.CONFLICT, "Fixture convergence does not match terminal evidence")
        # The terminal transition precedes this audit. Reconciliation can fill a
        # missing audit after a reopen, without applying the transition again.
        with self.store.transaction(immediate=True) as con:
            audit_id = f"fixture-final:{self.scope.attempt}"
            if con.execute("SELECT 1 FROM audit_records WHERE audit_id = ?", (audit_id,)).fetchone() is None:
                AuditLog().append(
                    con, audit_id=audit_id, project_id=self.scope.project, actor_id=_ACTOR,
                    action="fixture.runner.converged", payload={"state": current.value},
                )
        return current


def _seed(
    store: SQLiteStore, scope: _Scope, *,
    source_pin: _SourcePin | None = None, task_title: str = _LEGACY_TASK_TITLE,
) -> None:
    if source_pin is not None and (
        source_pin.project_id != scope.project or source_pin.issue_number != scope.pr
        or sha256(task_title.encode()).hexdigest() != source_pin.title_digest
    ):
        raise DomainError(ErrorCode.CONFLICT, "Fixture task does not match the source snapshot")
    task_id = source_pin.task_id if source_pin is not None else _LEGACY_TASK_ID
    revision = source_pin.config_revision_id if source_pin is not None else _LEGACY_REVISION
    store.create_project(scope.project, "Synthetic pilot")
    store.create_task(task_id, scope.project, task_title)
    store.create_run(scope.run, scope.project, task_id, state="running", config_revision_id=revision)
    store.create_step(scope.step, scope.project, scope.run, state="ready")
    if source_pin is not None:
        with store.transaction() as con:
            con.execute(_SOURCE_SCHEMA)
            con.execute(
                "INSERT INTO fixture_runner_source_pins VALUES (?, ?, ?)",
                (scope.project, scope.run, source_pin.encoded()),
            )


def _envelope(scope: _Scope, *, delivery: str, kind: WakeupKind, payload=None) -> WakeupEnvelope:
    return WakeupEnvelope(
        delivery, scope.project, scope.pr, scope.attempt, f"nonce:{delivery}", kind,
        _CLOCK, _CLOCK + timedelta(minutes=1), payload if payload is not None else {},
    )


def _require(result: bool) -> None:
    if not result:
        raise RuntimeError("fixture pilot invariant failed")


def _run_pilot_at(
    path: Path, *,
    source_pin: _SourcePin | None = None, task_title: str = "Synthetic owner task",
    first_runner: ManagedProcessRunner | None = None,
) -> dict[str, object]:
    """One shared dispatch/reopen journey for both owner fixture commands."""
    scope = _Scope(project=source_pin.project_id, pr=source_pin.issue_number) if source_pin else _Scope()
    wake = _envelope(scope, delivery="fixture-wake", kind=WakeupKind.WAKE_UP)
    with SQLiteStore.open(path) as store:
        _seed(store, scope, source_pin=source_pin, task_title=task_title)
        runner = first_runner if first_runner is not None else ManagedProcessRunner(runner_id=_RUNNER_ID)
        pilot = _FixturePilot(store, runner, scope, source_pin=source_pin)
        schedule = pilot.schedule()
        runner.fail_after_accept_once()
        _require(pilot.dispatch() is AttemptState.UNKNOWN)
        _require(pilot.receive(wake, wake.sign(_SIGNER)) == "acknowledged")
        _require(pilot.reconcile() is AttemptState.UNKNOWN)
    with SQLiteStore.open(path) as store:
        fresh_runner = ManagedProcessRunner(runner_id=_RUNNER_ID)
        pilot = _FixturePilot(store, fresh_runner, scope, source_pin=source_pin)
        _require(pilot.schedule().attempt_id == schedule.attempt_id)
        _require(pilot.dispatch() is AttemptState.UNKNOWN)
        _require(pilot.receive(wake, wake.sign(_SIGNER)) == "replayed")
        observation = pilot.dispatcher.observe(idempotency_key=scope.key)
        _require(observation is not None and observation.status is LaunchStatus.UNKNOWN)
        complete = _envelope(
            scope, delivery="fixture-result", kind=WakeupKind.COMPLETION,
            payload={"external_handle": observation.external_handle, "state": "succeeded"},
        )
        _require(pilot.receive(complete, complete.sign(_SIGNER)) == "reconcile")
        _require(pilot.dispatch() is AttemptState.UNKNOWN and not fresh_runner.snapshot())
    with SQLiteStore.open(path) as store:
        recovery_runner = ManagedProcessRunner(runner_id=_RUNNER_ID)
        pilot = _FixturePilot(store, recovery_runner, scope, source_pin=source_pin)
        _require(pilot.receive(complete, complete.sign(_SIGNER)) == "replayed")
        _require(pilot.reconcile() is AttemptState.SUCCEEDED)
        _require(pilot.reconcile() is AttemptState.SUCCEEDED and not recovery_runner.snapshot())
        _require(store.fetch_one("jobs", schedule.job_id)["state"] == "succeeded")
        with store.transaction() as con:
            attempts = con.execute("SELECT count(*) FROM attempts").fetchone()[0]
            launches = con.execute("SELECT count(*) FROM fixture_runner_acceptances").fetchone()[0]
            deliveries = con.execute("SELECT count(*) FROM fixture_runner_deliveries").fetchone()[0]
            actions = [entry.action for entry in AuditLog().list_for_project(con, scope.project)]
            _require(
                attempts == launches == 1 and deliveries == 2
                and actions.count("fixture.runner.acknowledged") == 1
                and actions.count("fixture.runner.reconcile") == 1
                and actions.count("fixture.runner.converged") == 1
            )
    return {
        "schema_version": 1, "evidence": "synthetic-only", "attempts": attempts,
        "accepted_launches": launches, "unique_deliveries": deliveries,
        "ambiguous_state": "unknown", "final_state": "succeeded",
    }


def run_pilot() -> dict[str, object]:
    """Run the fixed synthetic dispatch, restart, callback, and recovery journey."""
    with TemporaryDirectory(prefix="mandor-runner-pilot-") as directory:
        return _run_pilot_at(Path(directory) / "fixture.sqlite")


def main() -> int:
    if sys.argv[1:]:
        print("This synthetic fixture takes no arguments.", file=sys.stderr)
        return 2
    try:
        report = run_pilot()
    except Exception:  # noqa: BLE001 - fixture errors never expose runtime inputs
        print(json.dumps({"evidence": "synthetic-only", "error": "fixture_pilot_failed"}))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
