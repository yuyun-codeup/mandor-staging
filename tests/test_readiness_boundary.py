"""ApplicationBoundary readiness/liveness query tests."""

from __future__ import annotations

from mandor_lab.application import ApplicationBoundary
from mandor_lab.readiness import ReadinessInput, SecretReference
from mandor_lab.storage import SQLiteStore
from mandor_lab.transport.local import LocalTransport


def _evidence(project_id: str = "project-1") -> ReadinessInput:
    return ReadinessInput(
        project_id=project_id,
        schema_version=2,
        expected_schema_version=2,
        integrity_ok=True,
        config_valid=True,
        required_capabilities=("runner.launch",),
        capabilities={"runner.launch": True},
        secret_refs=(SecretReference("secret://mandor/runner", True),),
        queue_depth=0,
        queue_limit=10,
        outbox_age_seconds=0,
        outbox_age_limit_seconds=60,
        dead_letter_count=0,
        dead_letter_limit=0,
        recovery_count=0,
        recovery_limit=0,
        backup_valid=True,
        backup_age_seconds=1,
        backup_max_age_seconds=3600,
        audit_available=True,
        emergency_brake_active=False,
    )


def _transport(
    *,
    readiness_evidence=None,
    liveness_probe=None,
) -> tuple[SQLiteStore, LocalTransport]:
    store = SQLiteStore.open()
    boundary = ApplicationBoundary(
        store=store,
        readiness_evidence=readiness_evidence,
        liveness_probe=liveness_probe,
    )
    return store, LocalTransport(boundary)


def test_readiness_and_liveness_are_separate_queries() -> None:
    store, transport = _transport(
        readiness_evidence={"project-1": _evidence()},
        liveness_probe=lambda: True,
    )
    try:
        readiness = transport.handle(
            {
                "kind": "query",
                "name": "readiness",
                "correlation_id": "corr-readiness",
                "payload": {"project_id": "project-1"},
            }
        )
        assert readiness["ok"] is True
        assert readiness["data"]["ready"] is True
        assert readiness["data"]["publish_authorized"] is False
        assert readiness["correlation_id"] == "corr-readiness"

        liveness = transport.handle(
            {
                "kind": "query",
                "name": "liveness",
                "correlation_id": "corr-liveness",
                "payload": {},
            }
        )
        assert liveness == {
            "correlation_id": "corr-liveness",
            "ok": True,
            "data": {
                "alive": True,
                "reason_code": None,
                "message": "process is alive",
            },
        }
    finally:
        store.close()


def test_missing_evidence_is_safe_fail_closed() -> None:
    store, transport = _transport()
    try:
        response = transport.handle(
            {
                "kind": "query",
                "name": "readiness",
                "correlation_id": "corr-missing",
                "payload": {"project_id": "project-1"},
            }
        )
        assert response["ok"] is True
        assert response["data"]["ready"] is False
        assert response["data"]["publish_authorized"] is False
        assert response["data"]["checks"][0]["reason_code"] == "evidence_unavailable"
    finally:
        store.close()


def test_malformed_provider_output_returns_stable_error_without_raw_payload() -> None:
    store, transport = _transport(readiness_evidence={"project-1": {"secret": "raw"}})
    try:
        response = transport.handle(
            {
                "kind": "query",
                "name": "readiness",
                "correlation_id": "corr-malformed",
                "payload": {"project_id": "project-1"},
            }
        )
        assert response["ok"] is False
        assert response["error"]["code"] == "invalid_request"
        assert "raw" not in str(response)
        assert "secret" not in str(response)
    finally:
        store.close()


def test_provider_exception_is_safe_and_project_mismatch_is_readiness_false() -> None:
    def raising_source(_project_id: str):
        raise RuntimeError("provider payload secret")

    store, transport = _transport(readiness_evidence=raising_source)
    try:
        response = transport.handle(
            {
                "kind": "query",
                "name": "readiness",
                "correlation_id": "corr-provider",
                "payload": {"project_id": "project-1"},
            }
        )
        assert response["ok"] is False
        assert response["error"]["code"] == "invalid_request"
        assert "provider payload secret" not in str(response)
    finally:
        store.close()

    store, transport = _transport(readiness_evidence={"project-1": _evidence("project-2")})
    try:
        mismatch = transport.handle(
            {
                "kind": "query",
                "name": "readiness",
                "correlation_id": "corr-scope",
                "payload": {"project_id": "project-1"},
            }
        )
        assert mismatch["ok"] is True
        assert mismatch["data"]["ready"] is False
        assert mismatch["data"]["publish_authorized"] is False
        reasons = [item["reason_code"] for item in mismatch["data"]["checks"]]
        assert "project_scope_mismatch" in reasons
    finally:
        store.close()


def test_liveness_missing_source_does_not_claim_readiness() -> None:
    store, transport = _transport()
    try:
        liveness = transport.handle(
            {
                "kind": "query",
                "name": "liveness",
                "correlation_id": "corr-no-live",
                "payload": {},
            }
        )
        assert liveness["ok"] is True
        assert liveness["data"]["alive"] is False
        assert liveness["data"]["reason_code"] == "liveness_source_unavailable"
    finally:
        store.close()


def test_invalid_readiness_project_id_is_safe_and_preserves_correlation() -> None:
    cases = (
        {},
        {"project_id": ""},
        {"project_id": " "},
        {"project_id": 7},
    )
    store, transport = _transport()
    try:
        for index, payload in enumerate(cases):
            correlation_id = f"corr-invalid-project-{index}"
            response = transport.handle(
                {
                    "kind": "query",
                    "name": "readiness",
                    "correlation_id": correlation_id,
                    "payload": payload,
                }
            )
            assert response["ok"] is False
            assert response["correlation_id"] == correlation_id
            assert response["error"]["code"] == "invalid_request"
            assert "publish_authorized" not in response
            assert "secret" not in str(response)
    finally:
        store.close()


def test_liveness_probe_failures_are_safe_and_redacted() -> None:
    def raising_probe() -> bool:
        raise RuntimeError("opaque probe secret")

    probes = (lambda: "true", raising_probe)
    for index, probe in enumerate(probes):
        store, transport = _transport(liveness_probe=probe)
        try:
            correlation_id = f"corr-invalid-live-{index}"
            response = transport.handle(
                {
                    "kind": "query",
                    "name": "liveness",
                    "correlation_id": correlation_id,
                    "payload": {},
                }
            )
            assert response["ok"] is False
            assert response["correlation_id"] == correlation_id
            assert response["error"]["code"] == "invalid_request"
            assert "opaque probe secret" not in str(response)
        finally:
            store.close()


def test_invalid_readiness_request_does_not_mutate_health_or_authorize_publish() -> None:
    store, transport = _transport()
    try:
        before = transport.handle(
            {
                "kind": "query",
                "name": "health",
                "correlation_id": "corr-health-before",
                "payload": {},
            }
        )
        invalid = transport.handle(
            {
                "kind": "query",
                "name": "readiness",
                "correlation_id": "corr-invalid-mutation",
                "payload": {},
            }
        )
        after = transport.handle(
            {
                "kind": "query",
                "name": "health",
                "correlation_id": "corr-health-after",
                "payload": {},
            }
        )
        assert invalid["ok"] is False
        assert invalid["error"]["code"] == "invalid_request"
        assert "publish_authorized" not in invalid
        assert before["data"] == after["data"]
    finally:
        store.close()


def test_invalid_readiness_scope_skips_evidence_lookup_and_valid_calls_once() -> None:
    calls: list[str] = []

    def evidence_source(project_id: str) -> ReadinessInput:
        calls.append(project_id)
        return _evidence(project_id)

    store, transport = _transport(readiness_evidence=evidence_source)
    try:
        before = transport.handle(
            {
                "kind": "query",
                "name": "health",
                "correlation_id": "corr-preflight-before",
                "payload": {},
            }
        )
        invalid_cases = (
            {},
            {"project_id": ""},
            {"project_id": " "},
            {"project_id": 7},
        )
        for index, payload in enumerate(invalid_cases):
            response = transport.handle(
                {
                    "kind": "query",
                    "name": "readiness",
                    "correlation_id": f"corr-preflight-invalid-{index}",
                    "payload": payload,
                }
            )
            assert response["ok"] is False
            assert response["correlation_id"] == f"corr-preflight-invalid-{index}"
            assert response["error"]["code"] == "invalid_request"
            assert "publish_authorized" not in response
        assert calls == []

        valid = transport.handle(
            {
                "kind": "query",
                "name": "readiness",
                "correlation_id": "corr-preflight-valid",
                "payload": {"project_id": "project-1"},
            }
        )
        assert valid["ok"] is True
        assert valid["correlation_id"] == "corr-preflight-valid"
        assert valid["data"]["publish_authorized"] is False
        assert calls == ["project-1"]

        after = transport.handle(
            {
                "kind": "query",
                "name": "health",
                "correlation_id": "corr-preflight-after",
                "payload": {},
            }
        )
        assert before["data"] == after["data"]
    finally:
        store.close()
