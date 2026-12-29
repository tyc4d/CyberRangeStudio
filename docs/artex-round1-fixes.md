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
