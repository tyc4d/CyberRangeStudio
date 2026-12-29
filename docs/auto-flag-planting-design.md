# Automatic flag planting — design proposal (for review)

Status: proposal, 2026-12-30. Owner requirement: planting the flag must be automatic.
Reviewer: Codex (gpt-6.1-sol, ultra). After review and discussion this is implemented directly.

## 1. What happens today (verified in code)

- `apps/api/app/routers/exercises.py`: an instructor marks a scenario as an exercise by hand
  (`PUT /api/instructor/exercises/{scenario_id}`) and either types a flag or sets
  `seed_from_marker`. The marker is the `expected_marker` of the one vetted payload
  (`poc/runner/payloads.py`, Struts S2-045). It is a fixed constant, the same for every student.
- Nothing writes a flag into the lab. No file, no database row, no secret. Grep for a flag write in
  `iac/`, `deploy/`, `planner/` finds none.
- `planner/topology.py::compose_environment_plan` (training / kali-lab modes) already composes an
  internal store with synthetic data (`synthetic-pii-v1`) and records
  `environment_plan.objectives[]` (`composed-exfil-pii`: target host, port, table, attack path,
  `reachable`). The objective names where the sensitive data is, but holds no flag.

So today: exercise creation is manual, the flag is manual or a shared constant, and nothing is
planted. A scenario without the Struts payload has no automatic flag at all.

## 2. Goal

When a lab instance is deployed in a training mode, the platform plants a flag by itself at the
place that holds the sensitive information for that scenario, and scores against it. No typing by
the instructor. Honesty rules stay: nothing planted is presented as a fact from the report, and
the platform never says "planted" unless it read the flag back from the running lab.

## 3. Proposal

### 3.1 Where the flag goes: a planner decision, recorded in the plan
`compose_environment_plan` adds `flag_placement` to each objective (and creates a default
objective when none exists). Deterministic rules, no LLM call:

| Evidence in the IR | Placement | Detail |
|---|---|---|
| Personal data involved (existing `_pii_signal`) | `db_row` | one extra row in the seeded table of the PII store |
| Credential / account store (existing `_auth_signal`) | `db_row` | one row in `app_accounts` |
| Data theft from a file server / share / document | `file` | a file on that host, path from a fixed list per OS family |
| None of the above | `file` | on the target host of the last action of the attack chain that is deployable |

Each placement carries `epistemic_status: composed`, a rationale, and the evidence refs it rests
on, like every other composed element. `analysis` mode gets none.
If no placement host is deployable, the objective is kept with `flag_placement: null` and a note;
the exercise then offers only the existing typed / marker modes and the UI says why.

### 3.2 The flag value: derived per lab instance, never stored in the plan
`flag = "CR{" + hex(HMAC-SHA256(server_secret, scenario_id | owner_id | lab_generation))[:32] + "}"`

- `owner_id` = student id for a student lab, `instructor` for an instructor deployment.
- Each student gets a different flag, so sharing a flag does not score.
- No plaintext flag in the scenario IR, the exported bundle, logs, or deployment records.
  The export bundle carries the placement and a placeholder only.
- `server_secret` is created once in the data directory (0600), like the existing admin password.

### 3.3 Planting: after the lab is up, through the existing guest exec path
After `compose up` reports healthy, the deploy manager runs one planting step per placement,
using the same guarded exec used by probes (`exec_in_service` / `_pve_guest_exec`):
- `db_row`: a parameterised insert through the database client inside the store container.
- `file`: write the file inside the target container (or VM through QGA for a Windows target).
Then it reads the value back the same way. Only a successful read-back sets
`flag_state: planted`; otherwise `flag_state: failed` with the reason, and the lab is reported
as running without a planted flag (never silently).
The step is a named deploy stage (`flag`) in the live deploy events.
Reset re-plants with the same derivation, so a student's flag is stable across a reset.

Rejected alternative: pass the flag as a Compose environment variable to an init script. Simpler,
but the value would sit in the container environment and in the env file on the worker VM.

### 3.4 Exercise and scoring become automatic
- When a scenario with at least one planted placement is deployed in a training mode, an exercise
  record is created (or updated) with `flag_source: planted`. The instructor can still set name,
  difficulty and description, and can still switch to typed / marker.
- `POST /api/student/flag` for a `planted` exercise recomputes the caller's derived flag and
  compares in constant time. Existing attempt counting stays.
- The instructor view shows per student: placement, `flag_state`, solved or not. It can reveal a
  student's flag on request (audit-logged).

### 3.5 Contracts and UI
- `scenario-ir.schema.json`: `objectives[].flag_placement` {kind, host, service, table|path,
  epistemic_status, rationale}; deployment status gains `flag_state`.
- Topology page marks the host that holds the flag. Deploy page shows the `flag` stage.
  Exercises page shows `flag_source: planted` and the placement. Student page says what to look
  for in general terms (the objective description), not where the flag is.

## 4. Questions for the reviewer
1. Is exec-after-up with read-back the right planting mechanism for both Docker-on-worker-VM and
   kali-lab target VMs, or is there a path in the current backends where it cannot run?
2. HMAC-derived flag versus a stored random value per lab: any case where derivation breaks
   (lab generation changes, instructor redeploys, reset)?
3. The fallback placement (file on the last deployable action target): is it sound, or should a
   scenario with no sensitive-data evidence get no automatic flag?
4. Does anything here weaken the isolation, ownership or approval gates? In particular: does
   adding `flag_placement` to the plan change `ir_version` or invalidate an approved topology?
5. One flag per scenario, or user/root style staged flags along the attack path?
6. What is missing for tests (unit with fakes, and which live check the Lead must run on PVE)?

---

## 5. Decisions after Codex review (v2, 2026-12-30) — this section overrides section 3 where they differ

Review: `docs/auto-flag-planting-review.md`. Its section 8 (eight ordered steps) is adopted as the
implementation order. Decisions taken by the Lead on the points the review left open:

1. **Round model:** a new lab (stop/start, redeploy) opens a new flag round; a snapshot reset of the same
   worker keeps the round and re-plants. Old rounds keep their history; a solved old round does not solve a
   new one. Kali-lab reset stays unsupported and is shown as such.
2. **No sensitive-data evidence:** the scenario still gets one automatic flag as a separate objective kind
   `capture_artifact`, described as "a file the platform placed for the exercise". It is never described as
   the report's sensitive data. No supported host -> `flag_placement: null` with the reason.
3. **One scoring objective per lab round** (`scoring_objective_id`). Staged user/root flags are out of scope.
4. **Exercise definition first:** an approved teaching plan with a placement creates/updates the exercise
   definition (`flag_source: planted`, state `planned`); assignment works before anyone has deployed.
   A typed or marker flag chosen by an instructor is never replaced automatically.
5. **Placement is part of the approval:** generated with the topology before approval and bound by a
   `placement_digest`; changing it needs re-approval. Runtime state (planted/failed, round) never goes
   into the IR. Schema goes in `environment-plan.schema.json` (+ types.ts), not only scenario-ir.
6. **One shared `plant_and_verify(lab_context, approved_placement)`** called by both `manager.do_up` and
   `provisioning` (students do not go through the manager), with an explicit lab context (VMID, role,
   generation, nonce). Kali-lab plants in the Target VM's container, never via a student-selectable VMID.
7. **Placement profiles are a fixed whitelist** per image family (writable path/uid/mode, or
   db/table/column with an added flag column and a fixed row key). No profile -> unsupported. No removing
   `read_only`, no new mounts, ports or privileges for the flag. Windows/VM hosts: unsupported in v1.
8. **States:** planned / planting / planted / failed / unsupported / unknown. `planted` only after an exact
   read-back in the same fenced operation. `placement_verified` (management read-back) and
   `acquisition_verified` (reached from the student's side) are separate; planting never counts as a PoC
   pass or as exfiltration proven.
9. **Secrets:** key file with `key_id`, fail closed if a round's key is missing; no flag value in IR,
   Compose, env, export, records, journals, progress or API errors; ALL submissions (right or wrong) for planted
   exercises are stored as digest + length + verdict only, attempts and rate limit unchanged; instructor reveal is role-gated, `no-store`, audited without value.
10. **Students never get the placement:** role-filtered projection of the plan; a student-facing objective
    text without host ids.
