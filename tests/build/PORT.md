# Guided build port verification

## Files moved

- The eight guided skills live under `skills/`. Their directory names are `analytics-build`, `metrics-generation`, `eval-generation`, `accuracy-check`, `analytics-demo`, `analytics-toolkit`, `setup` and `source-survey`. They include their scripts, assets, agents and references.
- The dashboard, retrieval and answer-check guides formerly in the old ask skill live under `skills/analytics-build/references/`. Proof labels use the verified URL when Trident provides one and the definition name otherwise.
- `pyproject.toml`, `uv.lock`, `locked_runtime.py` and `runtime_check.py` are at the root. The host Python and schema copies are from `engine/src`. The engine itself is untouched.
- Guided-build tests and synthetic fixtures live under `tests/build/`. The large box-office history is split into text files and reassembled in a temporary test directory.
- `AGENTS.md`, `tools/check.py`, the manifests, README, privacy page and release note describe the guided flows and the build package boundary.

## Rules I had to widen

- Setup can download pinned build packages only through `prepare.py --apply` after showing the plan and getting approval. A version update can reuse that approval for the same selection and sources. Ordinary tool launches and setup checks stay offline. The original Windows and older-Python launcher still checks for a supported local interpreter.
- The existing shared usage hook now lists the guided skills and their public page names. It still sends only allowlisted names and no project data. The legacy build usage sender was removed.
- The plugin's local side page serves its selected run on loopback only. Its records identify the run on hosts without process-list access. The download checks still cover `ask`, which has no package setup path.

## Re-lock after the engine release

Replace `HASH_PLACEHOLDER` with the released wheel's verified SHA-256. Re-resolve the engine entry and check the project requirements, transitive pins, target markers and platform wheels for every optional group against the wheel metadata. The other pins and hashes are copied from the old lock.

## Removed from the source material

- The old core sign-in help, the definition-link CLI and registry-inspection CLI, the file-backed save hook and automatic receipt reader, and the legacy build usage sender, schema and configuration.
- Old private repository documentation links, design-system checkout references, and private PR and commit references in comments and examples. The public sample tour and public registry specification remain.
- Manual server-add commands and interpreter installation commands. Setup checks for an interpreter already available to the person.
- The retired old ask skill and the monorepo eval runners, gateway fixtures and golden transcripts. The demo and runtime check-question flows remain in the eight skills.

## Tests omitted

- Old core, multi-plugin packaging, release, or shared infrastructure. `test_cowork_skill_sync.py`, `test_tools.py`, `test_release.py`, `test_release_tags.py`, `test_emulator_batch.py`, `test_eval_harness.py`, `test_telemetry.py`, `test_registry_inspection.py`, `test_receipt_recording.py`.
- Old ask skill and its definition-link CLI. `test_ask_past_queries.py`, `test_definition_links.py`.
- Old eval runners and golden harnesses. `test_analytics_scenario_runner.py`, `test_scenario_grader.py`, `test_analytics_ux_eval_contracts.py`, `test_dashboard_history_speed.py`.
- Standalone engine tests superseded by the engine suite. The build-only tests from the Power BI routes and native-metric modules still run under tests/build. `test_compiler_review_points.py`, `test_compiler_unit_fallback.py`, `test_connector_connectivity.py`, `test_databricks_module.py`, `test_dax_all_keeps_numerator_filters.py`, `test_dax_compiler_gaps.py`, `test_dax_conformance_scalar_and_iterator.py`, `test_dax_conformance_sql_errors.py`, `test_dax_conformance_wrong_numbers.py`, `test_describe_timing.py`, `test_fabric_model_inputs.py`, `test_metric_validation.py`, `test_metrics_engine_growth.py`, `test_metrics_engine_native.py`, `test_powerbi_project.py`, `test_powerbi_routes.py`, `test_powerbi_template.py`, `test_powerbi_transport.py`, `test_snowflake_history.py`, `test_tableau_filters.py`, `test_tableau_published_lineage.py`, `test_tableau_titles.py`, `test_tableau_workbook_fixture.py`.

- The old monorepo cross-skill lint tool. `test_cross_skill_lint.py`.
- The retired definition-link CLI. `test_analytics_robustness.ProofLinkOrganizations`.

- The monorepo's multi-plugin journey catalogue. `test_journeys.py`.
- Removed core-hook cases in `test_publication_batches.py`. Receipt path selection, hook argument expansion, hook tamper rejection, and hook routing. The local batch tests check the exact inline payload and its digest.

- The old lock refresh tool and core publishing harness. `test_lock_metrics_runtime.py` and `test_publishing_harnesses.py`.
- The hook-native save receipt card. `test_route_moments.SavedMoment`.
- The old ask-specific answer card wording and direct-route progress wording. `test_review_followups.CardGuides` now checks the guided handoff and selected run.
- The old build usage sender. `test_helper_disclosure.NothingHidesHelpersOrSkipsTheGoAhead.test_the_readme_lists_the_usage_event_step_among_what_starts`.

### Cases replaced or removed inside carried modules

- test_analytics_robustness.py. The retired core CLI used to resolve definition links. `test_not_found_in_the_cli_organization_names_the_others`.
- test_analytics_setup.py. Replaced by setup-only download and update cases. `test_a_failed_download_is_tried_once_per_launch_and_again_later`, `test_a_script_launch_fetches_first_and_itself_stays_offline`, `test_a_tool_that_was_only_checked_is_never_fetched`, `test_a_wrong_hash_stops_the_launch_with_its_own_message`, `test_the_first_use_of_an_approved_tool_fetches_its_new_version_once`.
- test_auth_recovery.py. Replaced by the shared Trident connection case. `test_claude_fallback_and_cli_route_use_existing_core_plugin`.
- test_helper_disclosure.py. The old separate build sender was removed. `test_the_readme_lists_the_usage_event_step_among_what_starts`.
- test_publication_batches.py. The core receipt and argument expansion checks were removed with the hook. A local inline payload case replaces the two-host expansion case. `test_forty_definitions_use_two_calls_and_keep_sql_exact_in_both_hosts`, `test_no_payload_bodies_in_model_arguments_and_string_arguments_work`, `test_other_servers_are_never_expanded_and_bulk_has_no_skill_retry_notice`, `test_receipt_paths_are_relative_only_when_inside_the_current_directory`, `test_unsafe_or_changed_batches_are_refused_without_exposing_content`.
- test_review_followups.py. Replaced by the test for the explicit guided handoff and fresh execution. `test_a_run_on_this_machine_is_queried_only_through_the_helper`, `test_the_ask_skill_puts_the_answer_on_the_query_that_answers`.
- test_route_moments.py. Depends on the retired core receipts. `test_finalized_receipts_hand_over_the_saved_card`.

## Old ask handoffs

These are source line numbers at the pinned commit. Skill calls now name `ask`. Previous links to the dashboard, retrieval, answer checks and definition labels now point to the build guides. The existing `ask` skill follows the checked run when an explicit guided handoff provides one.

- accuracy-check/SKILL.md, source lines 26.
- accuracy-check/references/run.md, source lines 59, 85, 385.
- analytics-build/SKILL.md, source lines 10, 95, 96, 120, 132, 133.
- analytics-build/references/project.md, source lines 225, 229.
- analytics-build/references/setup/build-check.md, source lines 84.
- analytics-build/references/setup/checklist.md, source lines 40.
- analytics-build/references/setup/dashboard-flow.md, source lines 68.
- analytics-build/references/setup/preview-publish.md, source lines 44, 113.
- analytics-build/references/setup/ready.md, source lines 54, 86, 99, 111, 122.
- analytics-build/references/setup/save.md, source lines 102.
- analytics-build/references/setup/workbench.md, source lines 72.
- analytics-demo/flow.json, source lines 289, 294, 309, 331, 397, 659.
- metrics-generation/SKILL.md, source lines 3, 11.
- metrics-generation/references/dashboard.md, source lines 18.

## Save follow-ups

These lines mark where the next port step replaces existing Trident save instructions or the old core hook. Local plan, review, batching and readback behavior remain available.

- skills/accuracy-check/SKILL.md, lines 8.
- skills/accuracy-check/references/run.md, lines 3.
- skills/analytics-build/SKILL.md, lines 8.
- skills/analytics-build/references/conventions.md, lines 39.
- skills/analytics-build/references/project.md, lines 176.
- skills/analytics-build/references/setup/preview-publish.md, lines 3.
- skills/analytics-build/references/setup/ready.md, lines 3.
- skills/analytics-build/references/setup/save.md, lines 3, 69.
- skills/analytics-build/references/setup/workspace-access.md, lines 3.
- skills/analytics-build/scripts/dashboard.py, lines 55.
- skills/analytics-demo/SKILL.md, lines 8.
- skills/eval-generation/SKILL.md, lines 8.
- skills/metrics-generation/SKILL.md, lines 8.
- skills/metrics-generation/references/dashboard/resume.md, lines 3.
- skills/metrics-generation/references/metrics/publish.md, lines 3, 48, 134, 206.
- skills/metrics-generation/references/metrics/reconciliation.md, lines 3.
- skills/metrics-generation/references/metrics.md, lines 3.

## Verification

From the repository root, with the interpreter specified in the brief:

```sh
DO_NOT_TRACK=1 PYTHONPATH="$PWD/engine/src" /private/tmp/claude-501/s/411259939539/scratchpad/venv-pbix/bin/python -m unittest discover -s tests
DO_NOT_TRACK=1 PYTHONPATH="$PWD/engine/src" /private/tmp/claude-501/s/411259939539/scratchpad/venv-pbix/bin/python -m unittest discover -s tests/build
```

The side-page tests need loopback. Both full runs used a loopback-only sandbox and set
UV_OFFLINE=1. Three assertions failed in the build suite and failed the same way at
the pinned source commit. They remain in the suite.

- test_eval_scope.ScopeTest.test_every_side_view_line_a_check_result_returns_names_only_flags_its_command_takes. A written set contains show_first in addition to the question.
- test_eval_scope.ScopeTest.test_the_result_numbers_come_with_the_comparison. The result has no comparison bars where the test expects two.
- test_eval_scope.ScopeTest.test_with_a_callers_job_the_written_set_carries_no_question_of_its_own. A loaded set contains show_first with a caller-managed job.

The standalone run executed 1,317 tests with 3 failures and 8 skips. The 21
supplemental Windows, Power BI preparation and native required-filter tests passed
after they were added.

The skips were the engine wheel inventory test, because Hatchling was unavailable
offline, the binary Power BI decoder test, because its AdventureWorks PBIX fixture
was unavailable, and these six cases in test_metrics_module.RuntimeAcceptance,
because the published engine wheel and pinned runtime are unavailable:

- test_all_gates_resume_export_and_existing_publication_plan
- test_card_gate_rejects_nested_aggregate_and_accepts_the_repaired_answer
- test_compiler_review_hold_reaches_export_and_publication_without_prose_filtering
- test_input_is_staged_once_with_custody_and_reused_from_project
- test_no_engine_registry_destination_or_observer_and_no_early_export
- test_powerbi_and_tableau_use_the_original_readers_and_compiler

Repository discovery via make validate ran 1,751 tests. It reported the same three
pre-existing failures and one guided-port failure from the usage allowlist. The
allowlist now includes the static guided skill and page names, and its individual
test passed. The loopback client-disconnect regression passed after the HTTP handler
was updated. The standalone ask suite passed all 141 tests.

The directory checker, Python syntax checks and both Claude validators passed.
The local side-page and DOM tests ran. Browser and live connector verification are
pending.

## Assumptions

- Step 1 keeps the native inline save route as the fallback once the old hook is
  removed. A real Trident save remains unverified.
- The explicit guided handoff carries a selected run and its existing approvals.
  The standalone ask path keeps its existing rule order and local executor.
- The published wheel and re-lock are prerequisites for a fresh build runtime
  installation. The setup size for the engine uses the same estimate as BI Migration
  until the wheel's size is available.
