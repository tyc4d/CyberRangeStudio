# ARTEX Round 1 — fixes after the Codex review

Review: `docs/artex-round1-review.md` (on 9d31648). This file says what was changed for each finding and
which test covers it. Trace tests are in `apps/api/app/poc/test_trace.py`, module 8 tests in
`apps/api/app/validator/test_runner.py`.

## Findings

| # | Finding | Fix | Test |
|---|---|---|---|
| 01 | Trace and evidence readable by anyone | Both routes need an instructor session (`require_user("instructor")`) and send `Cache-Control: no-store`. The trace no longer carries module 8 checks. | `AccessTests`: anonymous 401, student 403 (assigned or not), instructor 200 |
| 02 | An old run shown with the new target and quotes | The runner writes a snapshot (plan host, target, service, quotes) into the hashed run log. The trace shows that record for the run, and today's plan apart from it, with `scenario_changed`. A run with no snapshot says "not recorded". | `test_old_run_keeps_its_own_target_and_quotes_when_the_plan_changes`, `test_run_without_a_snapshot_is_not_filled_in_from_the_plan` |
| 03 | Evidence of another batch shown | The evidence request names `run_id` and `sha256`. A different selected run or file gives 409 `stale`. The page checks run, position, kind and hash of the answer, and shows a reload notice otherwise. A result card uses a trace entry only when it is the same run. | `test_evidence_of_another_run_is_refused`, `test_stale_and_unavailable_evidence_are_distinct_conflicts`, browser cases `other` and `stale` |
| 04 | Odd stored rows pass | A row is used only if its log names this scenario and action. Only the run's own log file is readable. Redaction must hold in the result and in the sealed log. A row that cannot be verified is `unverifiable`, not "no run". | the four tests marked "Review 04a–d" |
| 05 | A readable file shown as proof | `verified` is `effect` only when the step is PASS by the existing rules and the registered marker is in the file, and `handover` only for a verified transfer. Otherwise the file has a neutral kind tag. | `test_a_readable_file_is_not_proof` |
| 06 | Ownership, plan and delivery mixed | Three fields and three labels: planned target, target with ownership checked, tested target. A VM or other host the report cannot deploy is `unknown`, not "original". | `test_ownership_checked_is_not_delivered`, `test_a_vm_guest_the_report_cannot_deploy_is_not_called_the_original_product` |
| 07 | One fake probe makes the whole chain pass | Module 8 `full_chain` is PASS only if module 9's chain validation passes; else PARTIAL with `full_chain_capped`. The level is renamed "Paths and whole chain". One probe that matches several steps reproduces none of them. | `test_one_probe_never_makes_the_whole_chain_pass`, `test_one_probe_does_not_reproduce_two_steps`, `test_the_real_chain_rules_refuse_a_chain_without_runs` |
| 08 | A probe PASS points at the wrong step | A check shared by several steps lists them in `action_refs` and names none. A passed probe points at the one step it matches. A single candidate with a different technique is not a match. A step roll-up lists `supported_by`. The path check's expected text says "attack probe" when one was used. | `test_a_probe_points_at_the_step_it_matches_not_the_first_listed` |
| 09 | Chain rows contradict the dialog | Chain rows are drawn only from the chain result: the run's tested host or the planned host (labelled), the required earlier steps in words, no connector lines. The result card shows the checked status, or the runner's report labelled as such. Technique precedence is the same in page and trace. | browser check |
| 10 | Report lost its own substitutes; quotes came from today's scenario | The report's own substitutes table is back. The plan-based card is gone from this page, and a note says when today's plan differs. Quotes in a check's trace come only from the report's `steps` record. | `test_report_keeps_each_step_as_it_stood_and_names_checks_by_kind`, browser check with an edited scenario |
| 11 | A GET writes | `service.build_plan(id, ir)` is pure. `trace` and `GET /report` use it and one IR. | `ReadOnlyTests` |
| 12 | Host, service and target resolved three ways | One resolver with the planner's id folding. No disabled or unplaced service. No guess when the answer is not unique. | `test_host_and_service_are_resolved_only_when_unique`, `test_a_step_finds_its_plan_host_through_the_planners_id_folding` |
| 13 | Probe source and substitute label | `pg_isready` records the target as its own source. "Substitute" is said only when the plan deploys one. Rows tag every target kind. | `test_probe_source_and_substitute_wording_follow_what_ran` |
| 14 | Report trace lacked service and direct evidence | Checks record `service` and `supported_by`. The text is titled "Saved observation", not "original output". The report's own file path is not shown as evidence. | same test as 10 |
| 15 | Expected and tested mixed | The dialog has "Plan (current scenario)" and "This run" as separate sections, with the run's recorded service, version, who chose a substitute, and the PoC source. | browser check |
| 16 | A live card showed "not tested, ownership failed, 0%" | A live step shows its stages only. Ownership is `verified`, `failed`, `not_checked` or `unknown`; the run log records which gate stopped a step. | `test_unmet_predecessor_is_not_an_ownership_failure` |
| 17 | Metric names and what they count | Metric titles say what is counted. A level's count uses the checks its verdict is made from. A failed segmentation check gives a page notice. | browser check |
| 18 | Replay card (not changed in the first pass) | It plays once, has no badge, a host with no step is "not tested", and its lines are the plan's connections only. The full rework is Round 2. | browser check |

## Language

- Check names are built in the UI language from the check's recorded kind, hosts and port.
- The plan's expected evidence is shown from UI strings. A predecessor block is worded in the UI language.
- `segmentation` and `os_identity` have labels and are in the schema and types.
- Wording fixed: a step without effect evidence "is not PASS" (not "is FAIL"); session is 工作階段; one
  term, 保真度, for Fidelity.
- Legacy `match_level` on a quote is kept.
- Still shown as stored, because they are saved records and not UI labels: module 8 `expected` and `observed`
  text (Chinese), the planner's reason a step cannot run, and runner failure reasons other than a predecessor
  block (English).

## Delete and merge suggestions

All 20 are applied, with two limits.

- Report, fidelity card: the four lists of step names are now four counts. "Let a count filter the step rows"
  is not built. The step rows are in the level 3 table.
- Version and substitute card: the per-row explanation is now a tooltip on the tag. The card footer keeps the
  one shared explanation.

## Behaviour that changed for users

- Module 8 `full_chain` cannot be PASS by itself. On a backend where PoC payloads cannot run it stays PARTIAL
  at best. This is the brief's rule for a full chain.
- Run logs made before this change have no snapshot. Their trace says the run did not record its target.
- Validation reports made before this change have no step record. Their trace says the report did not record
  the source text; run the validation again.

## Verification

- Full pytest, `tsc`, `i18n:check`, `vite build`: see the report to the Lead for the numbers of this commit.
- Browser check without a server: the built app in headless Chromium, every request answered from the built
  files or from payloads the real backend code produced from test fixtures. PoC and Report pages, zh-TW and
  en, at 1280, 430, 390 and 360 px, plus the cases "another run's evidence", "stale evidence" and "capped
  chain".
- Not done: no run against a live API, a deployment or Proxmox. The Playwright end-to-end suite was not run.
  The task forbids servers that touch Docker or PVE.

---

# Second review (on 8525f8d) — fixes

Review section: "複審 8525f8d" in `docs/artex-round1-review.md`.

## P0 — the same data through neighbouring routes

Every route under `/api/poc` and `/api/validate` now needs an instructor session and sends
`Cache-Control: no-store` (one shared dependency, `app.auth.require_instructor`, on both routers). Students
use `/api/student` only; nothing in the student flow calls these routes. The run-status answer no longer
carries the run log: `logs_tail` holds only the job id, run id, action and status.

Test: `AccessTests.test_every_poc_and_validation_route_refuses_anonymous_callers_and_students` lists every
mounted PoC and validation route (it fails if a new route is not in the list) and checks anonymous 401, bad
token 401 and student 403 (assigned), with no quote, output or file location in any answer.
`test_run_status_carries_no_output_quotes_or_file_locations` covers the status body.

Tests that drive these routes over HTTP use `app.testing.allow_instructor()` for their module.

## P1 — every link resolves to exactly one record, or fails closed

| Item | Fix | Test |
|---|---|---|
| A — a result card opened another batch | The trace gives each run its log hash (`log_sha256`). A result card is linked to a trace entry only when its own log hash is the same; times and the step id are not used. Without a match the card shows the runner's report, labelled, a "not this run" notice and a reload, and has no trace button. Chain rows take verdict, host and trace from one read (the trace now carries the chain verdict per step); if the chain answer differs from it, no row is drawn and the page asks to validate again. | `test_a_result_row_is_matched_to_its_trace_by_its_own_log_hash`; browser case `otherbatch` |
| B — an ambiguous step could still give a file | An ambiguous step has no selected run, for the summary and for the file route. | `test_two_attempts_for_one_action_choose_none` (both attempts refused) |
| C — a log could contradict itself; the plan chose another service than the trace | The runner seals stages and the ownership flag in the log. A run is `unverifiable` if the host whose ownership was checked is not the snapshot's host, or the row's stages or ownership flag differ from the sealed ones. One resolver (`traceability.choose_service`, `plan_host_id`) for plan, runner and trace: no disabled or unplaced service, no host or service guessed, a stale choice is a conflict and is not re-pointed. | `test_a_log_that_contradicts_itself_or_its_row_is_unverifiable`, `test_the_real_runner_seals_stages_and_ownership_in_the_log`, `test_plan_runner_and_trace_resolve_host_and_service_the_same_way` |
| D — a probe PASS carried another step's quote | A check has `action_ref` or `action_refs`, never both. The page uses the single step when there is one. A step roll-up lists the probes attributed to it (`supported_by`) apart from connections that only show an open path (`prerequisites`). | `test_a_probe_points_at_the_step_it_matches_not_the_first_listed`; browser check on the probe's dialog |
| E — a PASS on a substitute counted as the original | The probe's own check keeps its PASS. The step is PARTIAL, is not in `reproduced`, and says the technique was observed on the substitute. An unknown original stays unknown instead of repeating the substitute's name. | `test_a_probe_pass_on_a_substitute_is_not_a_reproduction_of_the_original`, `test_substitutes_name_the_original_software` |
| F — replay and versions from today's scenario | The replay places results by the host the report recorded for each step, is not drawn for a report with no step record, and says its hosts and lines are today's plan. Its fixed "exploit sent / lateral movement" captions are gone. The version card says it shows today's scenario. The "substitutes changed" note compares host, substitute and original, also when the report listed none. | browser cases |
| G — an old report still showed a whole-chain PASS | New reports carry `criteria_version` and the chain check they rest on (`chain_validation`: passes, time, job). A stored report without the version is shown as "recorded under earlier rules": a notice, a tag with the recorded value instead of a current verdict, and the stage marker reads its whole chain as not tested until the validation is run again. | `test_report_records_the_rules_and_the_chain_check_it_was_judged_by`; browser case `legacy` |

## P2

- Read-only: before anything is stored, a GET creates no database file (`test_a_cold_read_creates_no_database`,
  `test_reading_a_report_creates_no_database`).
- Wording: a chain that did not pass reads "not passed", not "fail"; the chain verdict says "current run
  batch"; the capped note says a passed chain validation is missing; the runner-report metric says it uses the
  runner's own report; the dialog heading is "Target", not "Tested on".
- A step roll-up's reason is worded in the UI language from a recorded key (`result_key`). Its target is
  called "tested" only when a probe attributed to the step ran.
- The step's scenario service, from the report's record, is shown in a roll-up's trace.
- 409 answers: "cannot be shown" and "belongs to another run" are worded apart.
- `docs/demo-scenario.md` no longer says harmless steps alone give a whole-chain PASS.
- Still stored text, not UI text: module 8 `expected` and probe `observed`, the planner's reason a step cannot
  run, and runner failure reasons other than a predecessor block.

## The 8 delete and merge items that were partly done

| # | Now |
|---:|---|
| 4 | A row shows only the planner's reason for that step. What each kind of check must show is said once under the table. |
| 5 | The select-all control is a visible button above the table at every width. |
| 8 | The "five metrics" self-introduction is removed. |
| 12 | The table has no "expected" column and keeps a short observation. The full text is in the trace. |
| 14 | A count jumps to the step rows it counts. The four lists are not back. |
| 15 | The "difference" column is removed; the shared limit is said once under the table. Each basis is explained once in the card footer as text, readable on touch. |
| 17 | Plan and run share one line only when host, product, version, chooser and service are all the same. Otherwise each keeps its own limit and chooser. |
| 19 | "(payload not delivered)" is gone from the ownership label. The dialog has the six stages in an expandable line, so they are readable without the result card. |
| 20 | The tooltip is removed. The stored text is offered only when it differs from the sentence shown. A supporting check is a link to that check, not a copy of its text. |

Also done: one reload control per dialog, the port shown once (with the service), and the attacker label not
repeated in the replay.

---

# Third review (on cb27d61) — fixes

Review section: "複審 cb27d61" in `docs/artex-round1-review.md`.

| Sev | Finding | Fix | Test |
|---|---|---|---|
| P0 | Anyone could read the source quotes through `GET /api/scenario/{id}` | All routes under `/api/scenario`, `/api/planning`, `/api/ingest`, `/api/iac` and the Attack Flow routes need an instructor session and are not cached (`app.auth.STAFF_ONLY`, the same list `/api/poc` and `/api/validate` use). One exception, decided in the route: `GET /api/scenario/{id}` answers an assigned student with the student view (`id`, `name`, `view`), an unassigned student with 403, and no session with 401. | `AccessTests.test_every_scenario_work_route_refuses_anonymous_callers_and_students` reads the route list from the app (so a new route is covered when it is added) and checks anonymous, bad token, unassigned student and assigned student on every route; `test_scenario_read_is_filtered_by_role` |
| P1 | The plan said host `web`, the run went to `db` | One rule, `traceability.run_host`: the run host is the step's own host, and a chosen service must live on that same host. A service that a host lists but that names another host fits neither. The plan picks no service in that case, `_compose_service_ref` returns nothing, and the runner refuses a request whose target is not the scenario's own answer (`blocked_by: target_mismatch`) before the ownership guard is reached. | `test_a_scenario_that_disagrees_about_a_service_host_is_refused_not_resolved` |
| P1 | A hashed log that contradicts itself still passed the chain | The check moved into `chain.evidence.execution_log`, the one function every verdict uses. A log whose sealed target, stages or ownership flag disagree with each other or with the row is no log: the step is not PASS, a hand-over is not verified, the chain does not pass, and the trace calls it unverifiable. | `test_a_hashed_log_that_contradicts_itself_cannot_support_a_chain_pass` (host, stages, ownership) |
| P1 | The chain header showed an old batch's PASS | The trace carries the chain verdict of its own read (`chain`). The page uses the chain answer only while it equals that in every part (whole chain, order, each hand-over, each step). Otherwise it shows no header, no rows and no whole-chain metric, and asks to validate again. | `test_the_trace_carries_the_chain_verdict_of_its_own_read`; browser case `oldchainpass` |
| P2 | A cold GET created `deployments.db` | The deployment-record reader answers "nothing" when the file does not exist. | `test_a_cold_read_creates_no_file_at_all` (no mock on that reader; the directory stays empty) |
| P2 | The export ZIP had no `no-store` | The `FileResponse` carries the header itself. | `test_the_export_file_itself_is_not_cached` (a real 200 file answer) |
| P2 | Per-substitute differences were gone from the Report | The difference the report recorded for a substitute is shown in that substitute's row. A difference recorded for several substitutes is shown once under the table, then the common limit once. | browser check |

Delete and merge items of this review: the per-row "see the rule below" sentence is removed; the four counts
are a summary with one "See the step checks" control; the substitute card on the IaC page no longer has a
Report variant, so the limit sentence has one place per page.

Callers changed because of the access rule:

- Tests run as an instructor through one fixture in `conftest.py`; tests about access are marked
  `real_access` and get the real checks.
- `scripts/e2e_demo.sh` signs in with `CR_USER` / `CR_PASS`. The two in-process probes in
  `tools/infra-validation` call `app.testing.allow_instructor()`. These three were not run here (they need
  Docker).
- `/api/deploy` is not changed in this round. Its answers carry no quotes or evidence.

---

# Fourth review (on 681fa8f) — fixes

Review section: "複審 681fa8f" in `docs/artex-round1-review.md`.

| Sev | Finding | Fix | Test |
|---|---|---|---|
| P0 | `/api/deploy` had no role check; the events WebSocket accepted anyone | Every `/api/deploy` HTTP route uses the shared instructor rule (`STAFF_ONLY`). The events WebSocket has the same rule (`require_instructor_socket`), checked before the socket is accepted. A browser cannot set a header on a WebSocket, so the page offers the session as the `cr-session` subprotocol; the token is not in the URL. `test_approved` and the topology approval are unchanged and apply after the role check. The student lab flow uses `/api/student` (provisioning) and is not touched. | `/api/deploy/` is in the app-derived route matrix (anonymous, bad token, unassigned and assigned student; the lifecycle functions must not be reached). `test_deploy_routes_keep_their_own_gates_for_an_instructor`, `test_deploy_events_socket_needs_an_instructor_session` (header and subprotocol), `test_the_student_lab_routes_do_not_go_through_the_instructor_routes` |
| P1 | `scripts/e2e_demo.sh` sent its PATCH without the session | The embedded Python gets the token and sends it. If a relation cannot be confirmed the script stops. | `tests/unit/test_demo_script_session.py` (static: every call carries the session; `bash -n`). The script was not run: it needs Docker. |

Delete and merge items of this review: the plan table has no "expected evidence" column (a config check's own
reason is under its method; the rule per method is under the table). A stock difference sentence is marked
`difference_default` by the validator and is not repeated in the substitutes table; only a difference written
for a substitute is shown.

Not run: the Playwright specs. They are not serverless: their config starts the API and the Vite server and
creates an account in the API's data store.

---

# Fifth review (on fcf3ea7) — fixes

Review section: "複審 fcf3ea7" in `docs/artex-round1-review.md`.

| Sev | Finding | Fix | Test |
|---|---|---|---|
| P1 | After a logout, an open deploy-events WebSocket still got new events | Two things. Logout tells every socket opened with that session to close (`events.revoke_session`). Each socket also checks its session before every event it sends, which covers a session that expires or is deleted with no logout. In both cases the socket is closed with 1008 and the event is not sent. Another instructor's socket is not touched. | `test_logout_closes_the_event_socket_and_no_later_event_is_sent`, `test_a_session_that_ends_without_a_logout_also_stops_the_event_socket`, `test_one_logout_leaves_another_instructors_socket_open` |
| P2 | The Report hid who chose each substitute | The validator records `chosen_by` as its own field. The substitutes table shows it per row in the UI language, and explains each kind once under the table. A stock difference sentence stays hidden; a difference written for one substitute stays in its row. | `test_substitutes_name_the_original_software` (extended); browser check |
| P2 | `scripts/e2e_demo.sh` with a custom `OUT` read the wrong scenario | `OUT` is made absolute, exported, and used by every embedded Python step. No fixed path is left. | `test_the_demo_script_reads_the_scenario_from_its_own_output_directory`, `test_the_relation_step_confirms_what_this_run_wrote` (runs only that step against a local stub with a custom `OUT`) |
| P3 | Repeated text for old reports | Reports stored before the fields were separate are read by content: a stock sentence is shown once (the common limit), and the chooser is taken from the stored text. The earlier-rules warning is the one notice at the top; the level keeps only its tag. | browser check |

---

# Sixth review (on ce77c85) — socket fixes

| Item | Fix | Test |
|---|---|---|
| A — a session that ended after the handshake still got the replay; an event that passed the check could go out after a logout | The session is checked again before the replay. Check and send are one step under a per-socket gate; a revoke takes the same gate, marks the socket revoked and only then returns. So after a logout has returned, that socket sends nothing: not an event queued before the revoke, and not one that was being checked. | `test_a_session_that_ends_before_the_replay_gets_no_replay`, `test_an_event_queued_before_a_revoke_is_not_sent_after_it` |
| B — an idle socket stayed subscribed after its session expired | The socket checks its session every `events.SESSION_CHECK_SECONDS` (15 s) while idle and closes itself when the session is gone. | `test_an_idle_socket_is_closed_when_its_session_expires` |

Also: the old-report tag now reads "Recorded then: PASS (not a current result)"; the earlier-rules wording is
only in the notice at the top.
