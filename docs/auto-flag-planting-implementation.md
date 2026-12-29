# Automatic flag planting — implementation notes

> **Superseded in part.** After the independent review (`auto-flag-impl-review.md`) the lab identity,
> timeout handling, approval, scoring eligibility, secrecy and role rules changed. What changed, per
> finding, and what is still unverified is in `auto-flag-impl-review-response.md`; where the two files
> differ, that one is right. In particular: `plant_lab` now takes what `planter.prepare()` returned before
> `up`; the flag travels on stdin; only an instructor session's approval plants anything; a stopped lab no
> longer scores; plan, IaC, record and export routes of a planted exercise need an instructor session.

Branch `agent/auto-flag`, 2026-12-30. Spec: `auto-flag-planting-design.md` section 5 and
`auto-flag-planting-review.md` sections 2–8. Everything below was tested with fakes only.
**No live Docker or PVE operation was run and no server was started.** The UI was type-checked and
built; it was not looked at in a browser (360–430 px and desktop still need a visual check).

## What was built

| Step (review §8) | Where |
| --- | --- |
| 1. Placement decided by the planner, before approval | `app/flags/profiles.py::add_flag_objective`, called from `planner/topology.py::compose_environment_plan` (training and kali-lab plan modes; analysis gets none). Schema: `environment-plan.schema.json` (`objectives`, `scoring_objective_id`, `flag_placement`, `approval.placement_digest`) and `types.ts`. Approval: `planner/approval.py` (code `placement_changed`), digest recorded in `routers/planning.py::approve_topology`. |
| 2. Exercise definition and runtime table | `store_auth.ensure_planted_exercise` (called on approval), `flag_source: planted`, migration `store_auth._migrate_flag_planting` (tables `flag_rounds`, `flag_audit`; new columns on `exercises` and `flag_submissions`). |
| 3. Whitelisted profiles | `profiles.PROFILES`: `container-tmp-file-v1`, `postgres-`, `mysql-`, `mariadb-synthetic-row-v1`. Fixed guest commands: `planter.guest_commands`. |
| 4. One shared planter | `planter.plant_and_verify(lab_context, approved_placement)`, reached through `planter.plant_lab` from `deploy/manager.py::_plant_flag` (up, already-running re-entry, reset) and `provisioning.py::_plant_flag` (student labs). Fence: `ProxmoxBackend.fenced_guest_session`. |
| 5. Key and rounds | `flags/keys.py` (file `flag-keys.json` beside `auth.db`, 0600, key ids), `flags/rounds.py`, scoring in `store_auth.submit_flag` → `rounds.scoring_flag`. |
| 6. States and stage | `planned / planting / planted / failed / unsupported / unknown`; stage `flag` in `deploy/events.py::STAGES`. |
| UI | `components/FlagState.tsx`, exercises, deploy and student pages, zh-TW + en. |

## Rules as implemented

- **Placement.** Personal-data objective → one row (`id = 9001`, column `exercise_note`) in the synthetic
  table of the PII store. No sensitive-data evidence → a separate `capture_artifact` objective: the file
  `/tmp/.cr-exercise/flag.txt` (mode 0444) on the deepest supported host that the plan's allowed
  connections let the attacker reach. No supported, reachable host → `flag_placement: null` plus
  `flag_placement_note`. One scoring objective per plan.
- **No new capability for the flag.** The file profile uses the `/tmp` tmpfs every generated container
  already has. The only Compose change is one nullable column (`exercise_note VARCHAR(64)`) in the two
  synthetic seed tables. No mount, port, privilege or `read_only` change (asserted in a test).
  **Consequence:** IaC generated before this change has the old seed SQL; regenerate IaC, and
  regenerate + re-approve the topology to get a placement. An old approved plan without the flag
  contract stays approved and simply plants nothing.
- **Rounds.** One round per lab. A new lab supersedes the owner's earlier rounds; a snapshot reset of the
  same worker keeps the round and plants again. A typed/marker ↔ planted switch bumps the exercise
  revision; rounds planted under an older revision no longer score.
- **Scoring.** Only the caller's own, non-superseded round, in state `planted` with a verified read-back.
  Otherwise HTTP 409 `flag_not_ready`, nothing counted or stored. Every submission to a planted exercise
  (right or wrong) is stored as sha256 digest + length + verdict; `submitted` is NULL. Attempt counting
  and the rate limit are unchanged (the rate limit is per student and exercise, across rounds).
- **Never planted without read-back.** `planted` is set only after a second, separate guest command
  returned exactly the flag (exit 0, empty stderr, one optional trailing newline). A timeout or an
  interruption after the write was sent is `unknown`. A `planting` row left by a dead API process reads
  as `unknown`.
- **Secrets.** The flag exists in memory, in the argv of the guest command and in the guest. Results,
  records, events and errors carry state and a reason code only. The PVE request journal already stores a
  hash and length of the command. The master key never leaves `flag-keys.json`.
- **Who sees the placement.** `main.py::hide_flag_placement` rewrites every JSON response that carries
  `flag_placement` unless the caller holds an instructor session (no session = filtered). The student
  exercise view carries only the objective kind and the state of the student's own flag.
- **Not a PoC pass.** `acquisition_verified` stays `null` (not tested). Nothing writes to the PoC store.

## Supported / unsupported

| | |
| --- | --- |
| Supported | Container file: nginx, httpd, tomcat, wordpress, struts2, solr images. Synthetic-table row: PostgreSQL, MySQL, MariaDB hosts that carry `seed_data`. Backends: Proxmox worker (instructor and per-student), kali-lab Target VM, local Docker (non-attack QA; D6 unchanged). |
| Unsupported (reported as such) | Windows and any `runtime: vm` host; stand-in (demo) hosts; hosts that are not deployed; hosts the attacker cannot reach in the plan; kali-lab reset; staged user/root flags; an "acquisition" check from the student's side. |

## Things the Lead should know

1. `_FILE_READ` uses `stat -c %a` and `wc -c`; the MySQL/MariaDB adapters use `MYSQL_PWD` with the root
   password from the container's own environment and the unix socket. These were chosen from the images'
   documentation and **have not run against the real images**. A strict rule (empty stderr on read-back)
   may turn a harmless client warning into `failed`; that is the honest direction, but check it live.
2. The already-running re-entry and the reset path take the worker identity from the scenario's own
   instructor `up` record (host id `worker`). The fence still proves the reservation generation. Student
   workers are never looked up this way.
3. `kali up` now also returns `target_generation_id` and `lab_nonce`. `provisioning` removes `lab_nonce`
   before anything is stored.
4. A student in an analysis-mode lab has a shell on the worker VM itself and can read any container. The
   flag does not change that; per-student flags only stop one student submitting another's string.
5. Routes that return a plan to a caller without an instructor session now omit the objective's host,
   path and description (one existing acceptance test was changed to read the topology as the instructor).
6. `docs/approved-scope.md` has no entry for this feature yet (the Lead owns that file).

## Live acceptance: what to exercise (review §7.2)

- Instructor path: `POST /api/planning/{id}/topology` → `.../topology/approve` → `POST /api/iac/{id}/generate`
  → `POST /api/deploy/{id}/up` (→ `manager.do_up` → `manager._plant_flag` → `planter.plant_lab` →
  `planter.plant_and_verify` → `ProxmoxBackend.fenced_guest_session`). Check `result["flag"]`, the `flag`
  stage on `/api/deploy/{id}/events`, and `GET /api/instructor/exercises/{id}/flag`.
- Reset: `POST /api/deploy/{id}/reset` (→ `manager._do_reset`): same `round_id`, `plant_count` + 1.
- Student path: `POST /api/student/lab/start` (→ `provisioning._provision` → `provisioning._plant_flag`),
  then `GET /api/student/exercise` (`flag_state`) and `POST /api/student/flag`.
- Kali path: the same with `CR_PVE_KALI_ENABLED=true`; confirm the write went to the Target VM
  (`flag_rounds.vmid` equals the lab's `target_vmid`).
- Engines: one scenario each whose PII store is PostgreSQL, MySQL and MariaDB; one without personal data
  (file profile).
- Reveal: `POST /api/instructor/exercises/{id}/rounds/{round_id}/reveal`; audit rows in `flag_audit`.
- Failure: make the write fail in a disposable lab; the lab stays running, the flag is `failed`,
  `POST /api/student/flag` answers 409.

## Tests

Following the review's §7.1 table: `app/flags/test_placement.py` (planner, schema, approval),
`app/flags/test_planter.py` (adapters, read-back, lifecycle, keys), `app/flags/test_deploy_paths.py`
(real backend fence on the fake farm, kali Target, instructor up/reset/down, stage events),
`tests/unit/test_flag_scoring.py` (definition, migration, derivation, scoring, roles, reveal),
`tests/unit/test_flag_student_labs.py` (student routing), and two cases in
`tests/acceptance/test_platform_acceptance.py` (through the API, kali-lab). Results are in the worker's
report to the Lead.
