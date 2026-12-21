import json
import subprocess
import sys
from dataclasses import replace
from datetime import timedelta

import pytest

from mandor_lab.domain.errors import DomainError, ErrorCode
from mandor_lab.domain.states import AttemptState
from mandor_lab.github.wakeup import WakeupConflict, WakeupExpired, WakeupKind
from mandor_lab.observability import AuditLog
from mandor_lab.runners import pilot
from mandor_lab.runners.contracts import RunnerCapability
from mandor_lab.runners.managed import ManagedProcessRunner
from mandor_lab.storage import SQLiteStore

_SCOPE = pilot._Scope()


def _runner():
    return ManagedProcessRunner(runner_id=pilot._RUNNER_ID)


def _signed(envelope):
    return envelope, envelope.sign(pilot._SIGNER)


def _start(store):
    pilot._seed(store, _SCOPE)
    fixture = pilot._FixturePilot(store, _runner(), _SCOPE)
    fixture.schedule()
    return fixture


def _complete(fixture, *, state="succeeded", delivery="fixture-result", handle=None):
    observation = fixture.dispatcher.observe(idempotency_key=_SCOPE.key)
    return pilot._envelope(
        _SCOPE, delivery=delivery, kind=WakeupKind.COMPLETION,
        payload={"state": state, "external_handle": handle or observation.external_handle},
    )


def test_disposable_pilot_cli_reports_exact_counts():
    result = subprocess.run(
        [sys.executable, "-m", "mandor_lab.runners.pilot"], text=True, capture_output=True, check=True
    )
    assert not result.stderr
    assert json.loads(result.stdout) == {
        "schema_version": 1,
        "evidence": "synthetic-only",
        "attempts": 1,
        "accepted_launches": 1,
        "unique_deliveries": 2,
        "ambiguous_state": "unknown",
        "final_state": "succeeded",
    }


@pytest.mark.parametrize(
    "change",
    [
        {"project_id": "other-project"},
        {"pr_number": 2},
        {"attempt_id": "other-attempt"},
    ],
)
def test_even_valid_signatures_cannot_cross_scope(change):
    with SQLiteStore.open() as store:
        fixture = _start(store)
        wrong = replace(pilot._envelope(_SCOPE, delivery="fixture-wake", kind=WakeupKind.WAKE_UP), **change)
        with pytest.raises(WakeupConflict):
            fixture.receive(*_signed(wrong))
        with store.transaction() as con:
            assert con.execute("SELECT count(*) FROM fixture_runner_deliveries").fetchone()[0] == 0
        assert fixture.reconcile() is AttemptState.PENDING


def test_capability_and_runner_binding_fail_before_scheduling():
    with SQLiteStore.open() as store:
        pilot._seed(store, _SCOPE)
        limited = _runner()
        limited.manifest = replace(limited.manifest, capabilities=frozenset({RunnerCapability.LAUNCH}))
        with pytest.raises(DomainError) as capability:
            pilot._FixturePilot(store, limited, _SCOPE)
        assert capability.value.code is ErrorCode.MISSING_CAPABILITY
        with pytest.raises(DomainError) as bound:
            pilot._FixturePilot(store, ManagedProcessRunner(runner_id="other-fixture"), _SCOPE)
        assert bound.value.code is ErrorCode.FORBIDDEN
        assert store.fetch_one("attempts", _SCOPE.attempt) is None


def test_reopen_denies_delivery_id_rebinding_and_nonce_reuse(tmp_path):
    path = tmp_path / "fixture.sqlite"
    wake = pilot._envelope(_SCOPE, delivery="fixture-wake", kind=WakeupKind.WAKE_UP)
    with SQLiteStore.open(path) as store:
        fixture = _start(store)
        assert fixture.receive(*_signed(wake)) == "acknowledged"
    with SQLiteStore.open(path) as store:
        fixture = pilot._FixturePilot(store, _runner(), _SCOPE)
        assert fixture.receive(*_signed(wake)) == "replayed"
        for conflict in (
            replace(wake, nonce="fixture-new-nonce"),
            replace(wake, delivery_id="fixture-other-delivery"),
        ):
            with pytest.raises(WakeupConflict):
                fixture.receive(*_signed(conflict))
        with pytest.raises(WakeupConflict):
            fixture.receive(wake, "sha256=" + "0" * 64)
        expired = replace(
            wake, issued_at=wake.issued_at - timedelta(minutes=2),
            expires_at=wake.expires_at - timedelta(minutes=2),
        )
        with pytest.raises(WakeupExpired):
            fixture.receive(*_signed(expired))
        with store.transaction() as con:
            assert con.execute("SELECT count(*) FROM fixture_runner_deliveries").fetchone()[0] == 1
        assert fixture.reconcile() is AttemptState.PENDING


def test_wrong_handle_and_conflicting_terminal_result_do_not_mutate(tmp_path):
    path = tmp_path / "fixture.sqlite"
    with SQLiteStore.open(path) as store:
        fixture = _start(store)
        assert fixture.dispatch() is AttemptState.RUNNING
        with pytest.raises(WakeupConflict):
            fixture.receive(*_signed(_complete(fixture, handle="fixture-other-handle")))
        assert fixture.reconcile() is AttemptState.RUNNING
        failed = _complete(fixture, state="failed")
        assert fixture.receive(*_signed(failed)) == "reconcile"
    with SQLiteStore.open(path) as store:
        runner = _runner()
        fixture = pilot._FixturePilot(store, runner, _SCOPE)
        with pytest.raises(WakeupConflict):
            fixture.receive(*_signed(_complete(fixture, delivery="fixture-conflicting-result")))
        assert fixture.reconcile() is AttemptState.FAILED
        assert fixture.receive(*_signed(failed)) == "replayed"
        assert not runner.snapshot()


def test_reopens_after_transition_to_finish_missing_audit_only(tmp_path, monkeypatch):
    path = tmp_path / "fixture.sqlite"
    with SQLiteStore.open(path) as store:
        fixture = _start(store)
        fixture.dispatcher.runner.fail_after_accept_once()
        assert fixture.dispatch() is AttemptState.UNKNOWN
        complete = _complete(fixture)
        fixture.receive(*_signed(complete))

        def crash(*args, **kwargs):
            raise RuntimeError("synthetic stop before audit commit")

        with monkeypatch.context() as patch:
            patch.setattr(AuditLog, "append", crash)
            with pytest.raises(RuntimeError, match="synthetic stop"):
                fixture.reconcile()
        before = store.fetch_one("attempts", _SCOPE.attempt)
        assert before["state"] == "succeeded"
    with SQLiteStore.open(path) as store:
        runner = _runner()
        fixture = pilot._FixturePilot(store, runner, _SCOPE)
        assert fixture.reconcile() is AttemptState.SUCCEEDED
        assert fixture.reconcile() is AttemptState.SUCCEEDED
        assert store.fetch_one("attempts", _SCOPE.attempt)["version"] == before["version"]
        assert not runner.snapshot()
        with store.transaction() as con:
            actions = [entry.action for entry in AuditLog().list_for_project(con, _SCOPE.project)]
        assert actions.count("fixture.runner.converged") == 1
