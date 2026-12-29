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

- The retired command-line connection helpers and the legacy build usage sender, schema and configuration.
- Old private repository documentation links, design-system checkout references, and private PR and commit references in comments and examples. The public sample tour and public registry specification remain.
- Manual server-add commands and interpreter installation commands. Setup checks for an interpreter already available to the person.
- The retired old ask skill and the monorepo eval runners, gateway fixtures and golden transcripts. The demo and runtime check-question flows remain in the eight skills.

## Tests omitted

- Multi-plugin packaging, release, or shared infrastructure. `test_cowork_skill_sync.py`, `test_tools.py`, `test_release.py`, `test_release_tags.py`, `test_emulator_batch.py`, `test_eval_harness.py`, `test_telemetry.py`, `test_registry_inspection.py`.
- Old ask skill and its definition-link CLI. `test_ask_past_queries.py`, `test_definition_links.py`.
- Old eval runners and golden harnesses. `test_analytics_scenario_runner.py`, `test_scenario_grader.py`, `test_analytics_ux_eval_contracts.py`, `test_dashboard_history_speed.py`.
- Standalone engine tests superseded by the engine suite. The build-only tests from the Power BI routes and native-metric modules still run under tests/build. `test_compiler_review_points.py`, `test_compiler_unit_fallback.py`, `test_connector_connectivity.py`, `test_databricks_module.py`, `test_dax_all_keeps_numerator_filters.py`, `test_dax_compiler_gaps.py`, `test_dax_conformance_scalar_and_iterator.py`, `test_dax_conformance_sql_errors.py`, `test_dax_conformance_wrong_numbers.py`, `test_describe_timing.py`, `test_fabric_model_inputs.py`, `test_metric_validation.py`, `test_metrics_engine_growth.py`, `test_metrics_engine_native.py`, `test_powerbi_project.py`, `test_powerbi_routes.py`, `test_powerbi_template.py`, `test_powerbi_transport.py`, `test_snowflake_history.py`, `test_tableau_filters.py`, `test_tableau_published_lineage.py`, `test_tableau_titles.py`, `test_tableau_workbook_fixture.py`.

- The old monorepo cross-skill lint tool. `test_cross_skill_lint.py`.
- The retired definition-link CLI. `test_analytics_robustness.ProofLinkOrganizations`.

- The monorepo's multi-plugin journey catalogue. `test_journeys.py`.

- The old lock refresh tool and publishing harness. `test_lock_metrics_runtime.py` and `test_publishing_harnesses.py`.
- The old ask-specific answer card wording and direct-route progress wording. `test_review_followups.CardGuides` now checks the guided handoff and selected run.
- The old build usage sender. `test_helper_disclosure.NothingHidesHelpersOrSkipsTheGoAhead.test_the_readme_lists_the_usage_event_step_among_what_starts`.

### Cases replaced or removed inside carried modules

- test_analytics_robustness.py. The retired CLI used to resolve definition links. `test_not_found_in_the_cli_organization_names_the_others`.
- test_analytics_setup.py. Replaced by setup-only download and update cases. `test_a_failed_download_is_tried_once_per_launch_and_again_later`, `test_a_script_launch_fetches_first_and_itself_stays_offline`, `test_a_tool_that_was_only_checked_is_never_fetched`, `test_a_wrong_hash_stops_the_launch_with_its_own_message`, `test_the_first_use_of_an_approved_tool_fetches_its_new_version_once`.
- test_auth_recovery.py. Replaced by the shared Trident connection case.
- test_helper_disclosure.py. The old separate build sender was removed. `test_the_readme_lists_the_usage_event_step_among_what_starts`.
- test_review_followups.py. Replaced by the test for the explicit guided handoff and fresh execution. `test_a_run_on_this_machine_is_queried_only_through_the_helper`, `test_the_ask_skill_puts_the_answer_on_the_query_that_answers`.

## Old ask handoffs

Source line numbers refer to the retired plugin at `e9526f4f`.

| Old handoff | Current path |
| --- | --- |
| `analytics-ask/SKILL.md`, frame the question and find the definition | `ask/SKILL.md` steps 1 to 3, and `ask/references/shared-metrics.md` for released team metrics and saved queries. |
| `analytics-ask/SKILL.md`, warehouse, SQL and explanation checks | `ask/SKILL.md` steps 4 and 5, `ask/references/warehouses.md`, and the build's `references/answer-checks.md`. |
| `analytics-ask/SKILL.md`, proof links and answer card | `ask/SKILL.md` step 6. The build retrieval guide keeps verified links and exact release readbacks for team answers. |
| `retrieval.md`, select a run or use a kept build | `ask.py definitions find` discovers this project's finished builds. `ask/references/built-definitions.md` chooses among checked results and keeps the recorded connection. |
| `retrieval.md`, local exploration and released metrics and queries | `PROJECT built-answer` runs the checked definition. `analytics-build/references/retrieval.md` retains the fresh release, warehouse and local execution paths. |
| `retrieval.md`, structured answer for an accuracy-check helper | `accuracy-check/references/run.md`. The helper answers from its assigned context variant. |
| `retrieval.md`, next question after a setup answer | The normal Ask answer keeps the single keep-rule question when it applies. Build and accuracy options remain in their own guides. |
| `next-steps.md`, dashboard from answers | `ask/references/built-definitions.md` links to the build's dashboard guide on request. |
| `next-steps.md`, no definition or published fit | `ask/SKILL.md` continues through the ordered sources and keeps the rule with approval. A missing release for an explicitly managed answer is still reported. |
| `next-steps.md`, wrong rule or corrected team metric | `ask/references/built-definitions.md` hands off to Edit or Propose on request. |
| `next-steps.md`, share an answer | `ask/references/shared-metrics.md` uses `publish_output`, the selected workspace and a lookup after an unclear reply. |
| `accuracy-check/SKILL.md` 26 and `accuracy-check/references/run.md` 59, 85, 385 | Accuracy answers call `ask` with the selected context. The accuracy guide owns sharing and continuation. |
| `analytics-build/SKILL.md` 10, 95, 96, 120, 132, 133 and `analytics-build/references/project.md` 225, 229 | Build passes its selected run to `ask`. The project guide links to retrieval for fresh execution and released context. |
| `analytics-build/references/setup/build-check.md` 84, `checklist.md` 40, `dashboard-flow.md` 68 | The build guides use the answer checks and send the person's question to `ask`. |
| `analytics-build/references/setup/preview-publish.md` 44, 113 and `ready.md` 54, 86, 99, 111, 122 | Keep-local and Ready hand off to `ask` through the retrieval guide. |
| `analytics-build/references/setup/save.md` 102 and `workbench.md` 72 | The saved build and workbench pass their selected definitions to `ask`. |
| `analytics-demo/flow.json` 289, 294, 309, 331, 397, 659 | The demo calls `ask` with the prepared run and owns the demo's follow-up choices. |
| `metrics-generation/SKILL.md` 3, 11 and `metrics-generation/references/dashboard.md` 18 | Questions go to `ask`. Edits and the comparison with the actual dashboard stay in metrics generation. |

## Step 2 sources

| Source | Status | Guided build coverage |
| --- | --- | --- |
| PR 247 | Taken | The approved plan produces checked batch files. The Trident upload path and inline path use the same local reservation and result records. A lost reply triggers a workspace lookup and definition readback. |
| PR 273 | Taken | Result files are split across digest prefixes. The tests record 150 metrics and a saved query and finalize in a new process. |
| PR 360 | Taken | A source-declared measure can keep its name even when it names a dimension. Authored names still follow the existing check. |
| PR 272 | Taken | Query history reads Databricks typed arrays, including null cells. |
| PR 274 | Left out | Fixed date windows require a change in the engine checkout. See below. |
| PR 263 | Taken | Guided warehouse checks and answers both use the recorded tool's input mode. The local helper holds inputs it cannot pass safely. |
| PR 291 | Taken with the Trident connection | Dashboard workspace checks use the connected registry tools. Definition links use the verified URL from that connection. The retired command-line clients and their engine integrations were left out. |
| PR 353 | Taken | Scope tests select terminal output explicitly, including when the suite runs inside Claude desktop. The separate scenario grader was not carried into this checkout. |
| PR 253 | Taken | The Codex terminal opens the progress page once, or shows the address when the browser cannot open. Desktop and editor sessions keep their existing route. |

The guided export and Ask share the metric definition fields for formula, source SQL,
mandatory filters and dimensions. The guided export also preserves `source.table` for
table-only engine cards and keeps explicit joins and parameter and dimension metadata
when present. Ask usually supplies the whole FROM clause as `source.sql`. Both source
shapes are in the checked-in contract. Changing them can affect how aliases and joins
are resolved, so the save sends the reviewed body exactly as checked.

## Fixed date windows in the engine

`metrics_agent.stages.x1_propose._ingest` refuses `SUM(amount)` over
`(SELECT amount FROM orders WHERE order_date BETWEEN '2025-01-01' AND '2025-01-31')`
when the date predicate is recorded as an `in_source` filter. The gate requires the
column in `mandatory_filters` and then rejects the date literals there. The engine
fix needs to require the date window in `optional_filters` and keep other source
filters mandatory. The gate instructions and engine regression tests should agree.

## Verification

Step 2 includes simulated Trident tests for file preparation, inline dispatch, a lost
reply, all items refused, one conflict among 40, resume in a new process, and the
difference between a saved head and a released definition. Trident was not called.
The shared test setup uses `BROWSER=true` and the page fixtures stop their servers
before removing their temporary runs.

The full `tests` suite ran 1,820 tests and the `tests/build` suite ran 1,376. Each
had 8 skips, no failures, and no side-page server left running.

## Guided Ask verification

Some tests need a local web server or the home folder, so they fail in a sandbox that refuses those. Outside of one, the
whole suite passes and leaves no page server running.

## How guided Ask behaves

Written expected values use the precision they show. An ambiguous result records a reason without holding the metric.
Accuracy grading keeps the labels returned by both queries.

Dashboard comparisons feed the existing tile totals and save counts. Local checks still run one pair at a time. Warehouse
checks group up to 25 pairs in one statement, checkpoint the plan in the run, and retry failed groups in smaller parts.
The recorded warehouse test starts 30 pairs in two statements, resumes in a fresh command, and compares 29 pairs
when one fails. A missing comparison does not block an older finished build. A structural check keeps the comparison
and any mismatch for the same definition.

The published Ask sharing wording is back. An unreadable build folder is skipped. The shared test setup removes the
desktop host from test commands, and the browser safety test checks for page startup records before cleaning up the run.

On five synthetic builds with 200 metrics each, the median of seven `definitions find` calls was 69.0 ms before
and 69.3 ms after. SQL composition accounted for about 4 ms of the profiled run, so lookup still composes each
candidate's SQL and can match words in it.

## Still open

- Port the fixed-date proposal gate with the next engine change.
- Publish the engine wheel and refresh the lock before testing a fresh runtime installation.
- Verify live connectors and check the Codex terminal progress page in a real browser.
