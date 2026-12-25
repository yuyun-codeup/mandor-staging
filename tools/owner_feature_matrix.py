"""Fixed registry of existing fixture suites used by the owner entry point."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Feature:
    issues: tuple[int, ...]
    files: tuple[str, ...]
    witnesses: tuple[tuple[str, str], ...]
    preview: bool = False
    single_case: tuple[str, str] | None = None
    named_only: bool = False


FEATURES = {
    "preview": Feature(
        (27, 72, 109), ("test_operator_dashboard", "test_owner_preview_bundle"),
        (("test_operator_dashboard", "test_rebuilt_fixture_has_canonical_signals_and_never_exports_private_data"),
         ("test_owner_preview_bundle", "test_changed_unexpected_and_missing_bundle_files_fail_closed")),
        preview=True,
    ),
    "owner-e2e": Feature(
        (7, 108), ("test_owner_e2e", "test_qa1_milestone"),
        (("test_owner_e2e", "test_owner_entrypoint_runs_every_case"),
         ("test_owner_e2e", "test_review_evidence_failures_do_not_call_fake_publisher")),
    ),
    "queue": Feature(
        (5, 34, 75, 102, 121, 139),
        ("test_dispatch_queue", "test_scheduler_recovery", "test_benchmark_evidence", "test_sqlite_contention_driver"),
        (("test_dispatch_queue", "test_job_fence_rollover_between_prepare_and_dispatch_never_launches"),
         ("test_dispatch_queue", "test_reclaimed_unknown_dispatch_observes_only_even_when_result_missing"),
         ("test_benchmark_evidence", "test_fixture_evidence_entrypoint")),
        single_case=("test_sqlite_contention_driver", "test_short_ci_entrypoint_reports_real_separate_writers_and_recovery"),
    ),
    "quota": Feature(
        (28, 120), ("test_durable_project_quota", "test_project_quota_audit_boundary"),
        (("test_durable_project_quota", "test_owner_command_succeeds_and_outputs_only_synthetic_totals"),
         ("test_durable_project_quota", "test_concurrent_connections_cannot_double_reserve")),
    ),
    "topology": Feature(
        (10, 29, 119), ("test_topology_rehearsal", "test_repo_topology", "test_github_boundary"),
        (("test_topology_rehearsal", "test_installed_cli_rehearsal_is_repeatable_and_has_no_io_inputs"),
         ("test_github_boundary", "test_missing_fixture_never_falls_back_to_live_network")),
    ),
    "artifacts": Feature(
        (32, 71, 115, 126),
        ("test_artifact_batch_rehearsal", "test_artifact_restore_rehearsal", "test_object_review_evidence"),
        (("test_artifact_batch_rehearsal", "test_cli_uses_installed_entry_point_without_paths"),
         ("test_object_review_evidence", "test_owner_command_reopens_and_reports_only_structured_fixture_outcomes"),
         ("test_object_review_evidence", "test_verifying_object_evidence_never_enables_the_existing_local_publisher")),
    ),
    "incident": Feature(
        (125,), ("test_incident_tabletop",),
        (("test_incident_tabletop", "test_installed_cli_deterministic_with_recovered_held_and_foreign_evidence_cases"),),
    ),
    "policy": Feature(
        (30, 101, 128), ("test_release_policy_explanation", "test_release_evidence"),
        (("test_release_policy_explanation", "test_missing_and_manual_policy_never_promote_even_with_all_other_checks_valid"),
         ("test_release_policy_explanation", "test_actual_owner_entry_is_read_only_and_never_has_a_go_flag")),
    ),
    "runner": Feature(
        (11, 35, 116), ("test_durable_runner_pilot", "test_github_wakeup"),
        (("test_durable_runner_pilot", "test_disposable_pilot_cli_reports_exact_counts"),
         ("test_durable_runner_pilot", "test_reopen_denies_delivery_id_rebinding_and_nonce_reuse")),
    ),
    "recorded-runner": Feature(
        (10, 13, 116, 132), ("test_recorded_runner_pilot",),
        (("test_recorded_runner_pilot", "test_owner_cli_reports_only_aggregate_results"),
         ("test_recorded_runner_pilot", "test_actual_runner_request_consumes_the_same_pin_persisted_on_the_run"),
         ("test_recorded_runner_pilot", "test_failed_preflight_never_creates_a_run_or_calls_launch")),
    ),
    "project-restore": Feature(
        (28, 100, 130), ("test_project_restore", "test_project_quota_restore"),
        (("test_project_quota_restore", "test_cli_from_checkout_emits_deterministic_only_aggregates"),
         ("test_project_quota_restore", "test_reopened_accounting_receipt_neither_authorizes_other_actor_nor_spends_twice")),
    ),
    "config-restart": Feature(
        (8, 12, 135, 151), ("test_config_sqlite",),
        (("test_config_sqlite", "test_memory_injection_and_owner_cli"),
         ("test_config_sqlite", "test_additive_migration_and_local_application_reopen"),
         ("test_config_sqlite", "test_competing_pointer_moves_are_idempotent_or_stale_conflict"),
         ("test_config_sqlite", "test_aba_and_rollback_audit_failure_are_fail_closed"),
         ("test_config_sqlite", "test_other_project_available_reference_cannot_be_seen_or_used")),
    ),
    "operator-readiness": Feature(
        (12, 31, 33, 53, 110),
        ("test_operator_dry_run", "test_readiness_boundary", "test_workflow_catalog", "test_advanced_observability"),
        (("test_operator_dry_run", "test_operator_fixture_happy_path"),
         ("test_readiness_boundary", "test_missing_evidence_is_safe_fail_closed"),
         ("test_workflow_catalog", "test_registry_binding_migration_and_run_snapshot_are_version_pinned"),
         ("test_advanced_observability", "test_projection_rebuild_is_deterministic_and_secret_safe")),
    ),
    "mandor-distribution": Feature(
        (163, 164, 166, 167, 168), ("test_uv_distribution_check",),
        (("test_uv_distribution_check", "test_record_must_match_the_exact_wheel_inventory"),),
        named_only=True,
    ),
    "plugin-lifecycle": Feature(
        (164, 168), ("test_plugins", "test_plugins_cli"),
        (("test_plugins_cli", "test_scoped_cli_lifecycle_and_safe_errors"),
         ("test_plugins", "test_committed_audit_is_private_project_scoped_paginated_and_persistent"),
         ("test_plugins", "test_refused_audit_insert_rolls_back_mutation_after_reopen")),
        named_only=True,
    ),
    "local-operator-desk": Feature(
        (165, 168), ("test_local_dashboard_app", "test_owner_joined_desk"),
        (("test_local_dashboard_app", "test_reject_writable_or_wal_sources_without_creating_sidecars"),
         ("test_local_dashboard_app", "test_registry_attachment_uses_real_scoped_read_api"),
         ("test_owner_joined_desk", "test_only_enabled_matching_project_and_run_expose_six_reopened_states")),
        named_only=True,
    ),
    "orca-recorded": Feature(
        (166, 168), ("test_orca_registry", "test_orca_observer"),
        (("test_orca_registry", "test_installed_entrypoints_without_checkout_or_network"),
         ("test_orca_observer", "test_recorded_file_at_boundary_and_symlink_denial"),
         ("test_orca_observer", "test_projection_strips_names_absolute_paths_and_free_form_status")),
        named_only=True,
    ),
    "specify-workflow": Feature(
        (167, 168), ("test_specify_definition", "test_specify_runtime"),
        (("test_specify_definition", "test_official_pinned_unmodified_sdd_and_canonical_roundtrip"),
         ("test_specify_runtime", "test_start_pause_restart_stale_gates_replay_and_terminal"),
         ("test_specify_runtime", "test_immutable_snapshot_and_binding"),
         ("test_specify_runtime", "test_concurrent_verdict_exactly_once_across_connections")),
        named_only=True,
    ),
    "integrated-wave": Feature(
        (28, 29, 30, 32, 34, 163, 164, 165, 166, 167, 168, 188),
        ("test_integrated_owner_wave",),
        (
            ("test_integrated_owner_wave", "test_integrated_owner_wave_preserves_safe_boundaries"),
            ("test_integrated_owner_wave", "test_integrated_owner_wave_projects_artifacts_queue_and_scale"),
            ("test_integrated_owner_wave", "test_integrated_owner_wave_rejects_foreign_scope_and_drift"),
        ),
        named_only=True,
    ),
}

# Intentionally not selected by the runner: nothing here is reported as a pass.
PENDING = (
    ("staging_rehearsal_and_sign_off", (12, 53), "real_environment_required"),
    ("orca_desktop_live", (166,), "authorized_desktop_session_not_tested"),
    ("real_provider_e2e", (13,), "sandbox_provider_and_owner_approval_required"),
    ("production_release_and_rollout", (27, 28, 29, 30, 32, 34), "separate_readiness_and_release_authority_required"),
)
