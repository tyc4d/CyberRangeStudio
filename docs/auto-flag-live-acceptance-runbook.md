# Runbook: one live acceptance of automatic flag planting

For the Lead. Scope and conditions are those of the sixth and seventh reviews (`auto-flag-impl-review.md`,
sections 「複審 c2ab0f5」 and 「複審 84dd592」) and of `auto-flag-planting-review.md` §7.2. This file adds no claim of its own: nothing in it
has been run against a real PVE, a real guest or a real database. Where it names an API field or a table, that
is where the code writes the value; whether the value appears as expected is what the acceptance finds out.

**Scope of the GO:** one controlled run. Instructor path only, PostgreSQL synthetic-row profile, one new
disposable zero-NIC worker, a single operator, no student accounts.

**Not in scope, and not proven by this run:** the FILE profile, Kali, MySQL, MariaDB, local Docker, student
labs, a student obtaining the flag, and live scoring. Without a student account no correct / wrong / old-flag
submission can be made on the real system; record those three as "not verified live; offline doubles pass"
(for example `tests/unit/test_flag_student_labs.py`), never as a live PASS. If the acceptance is defined to
need the three live scoring results, it is a NO-GO under "no student accounts": stop, do not work around the
role guard.

## 1. Pre-conditions (all must hold before step 1)

A pre-condition without evidence is not met: stop. Do not tick a capability that is still to be shown.

1. **Product approval is recorded.** `docs/approved-scope.md` has no entry for this feature. The product
   owner approves it and the Lead records it there first. The Lead cannot treat it as approved on their own.
2. The API runs `agent/auto-flag` at the reviewed commit or later, and only this one API process uses the farm:
   no older API version, no other PVE writer or reaper, no background rebuild, no out-of-band change on PVE
   during the run.
3. Accounts: instructor account(s) only. No student account and no student session exists. Records and
   journals are readable by the person running the acceptance only. (Location masking is by pattern and
   context; this condition is what makes that acceptable for this run.)
4. One operator. Plan, approval, Compose and the control plane are frozen for the duration.
5. The scenario's teaching plan has a personal-data objective whose store is PostgreSQL, so that the placement
   is `postgres-synthetic-row-v1` on that host. A plan that yields the file profile is out of scope: stop.
6. The farm's existing gates are in force: quota, capacity, pool `cr-range`, worker VMID range, protected VMIDs
   untouched, node-wide egress scan, isolation. No NIC, port, mount or privilege is added; D6 is not touched;
   no bridge, ACL, template or existing VM is changed. `GET /api/deploy/$S/preflight` (step 5) shows only what
   the backend can read at that moment (bridge, template, pool, capacity). It is **not** evidence about the
   new VM: its ownership, the node-wide egress scan and its isolation after deployment are recorded from the
   real `up` in step 6.
7. **Durable paths.** `CR_PVE_RESERVATION_DB` (and so `<that path>.flagops`), `CR_DATA_DIR/auth.db`,
   `CR_DATA_DIR/flag-keys.json` and `CR_DATA_DIR/flag-void/` are on one host, on a local file system,
   writable, and are the same files at the same paths after an API restart. Not a temporary directory, not a
   copy. Shown before step 1 (for example: the configured paths, that they exist after a restart of the API).
8. **Guest capability, shown before the new worker exists.** The worker of this run is only created by `up`
   in step 6, so its capabilities cannot be tested on it beforehand. What is needed instead is redacted
   evidence from a worker of the **same template and the same images**, or from a separate, authorised
   preflight stage, obtained **with a value that is not a secret**: QGA accepts stdin (`input-data`) for a
   guest command; `docker compose ps -q`, `docker inspect --format`, `docker exec -i -e`, `/usr/bin/timeout`
   and `sha256sum` exist in the worker; the PostgreSQL image has `psql` and accepts the session settings that
   switch statement logging off; the `/proc` scan runs as root in the worker and answers `gone <n>`. Without
   that evidence: stop.
9. A manual reconciliation procedure exists for the case "an operation has no process id and the VM is not
   provably its own": the API then keeps the block and the capacity on purpose. That procedure identifies and
   removes the **original** instance by hand. It never deletes an operation row, never changes a deadline and
   never reuses the VMID.
10. If the controlled failure of step 11 is to be run: the method is fixed beforehand, touches only this run's
    VM, and has a safe way back. If it is not run, step 11 is recorded as "not verified".
11. An approved, read-only way to check the planted row in the guest independently (see step 6b) is agreed
    beforehand, or it is decided beforehand that step 6b will be recorded as "not verified independently".

## 2. Environment

Set for the API process (values for secrets come from `.env`, never from this file):

| Variable | Value |
| --- | --- |
| `CR_DEPLOY_BACKEND` | `proxmox` |
| `CR_PVE_MODE` | `live` |
| `CR_PVE_LIVE_ENABLED` | `true` |
| `CR_PVE_URL`, `CR_PVE_FINGERPRINT`, `CR_PVE_TOKEN_ID`, `CR_PVE_TOKEN_SECRET` | the approved endpoint, pinned fingerprint and runtime token |
| `CR_PVE_RESERVATION_DB` | an **absolute** path, set explicitly; live mode refuses to start without it or with a relative path. The flag-operation records are in the file beside it: `<that path>.flagops`. Both must persist across an API restart at this same path (pre-condition 7). |
| `CR_DATA_DIR` | the data directory of this run, on a local file system, persistent across an API restart. It holds `auth.db` (exercises, flag rounds, audit), `flag-keys.json` (0600) and `flag-void/` (void markers and their lock file). |
| `CR_ADMIN_USER`, `CR_ADMIN_PASS` | the instructor account that is created on first start |
| `CR_PVE_KALI_ENABLED` | unset or `false` |

Node, pool, datastore, bridge and template are fixed by the approved design and must not be overridden.

## 3. Steps, in order

`$S` is the scenario id; every call below carries the instructor's `Authorization: Bearer <token>`. An
approval sent without an instructor session answers 200 but gives no right to plant; do not take that 200 as
approval.

| # | Call | Expect | Record (no flag, no key, no nonce, no placement text in the evidence) |
| --- | --- | --- | --- |
| 0 | `POST /api/auth/login` | a token | the instructor's username; that no student account exists |
| 1 | `POST /api/planning/$S/topology` then `GET /api/planning/$S/topology` | one scoring objective with a `db_row` placement, profile `postgres-synthetic-row-v1` | scenario id, `ir_version`, that the profile is the PostgreSQL row profile (not the host or table) |
| 2 | `POST /api/planning/$S/topology/approve` `{"approved": true}` | `approval.placement_digest` present; `approved_by` is the instructor's username | `connections_digest`, `placement_digest`, approved IR version |
| 3 | `GET /api/instructor/exercises` | the scenario's exercise with `flag_source: planted`, `plan_flag.approved: true`. If it is not `planted`, stop: nothing will be planted, and the 403 answers of step 8 do not apply. | exercise `revision`, `flag_source` |
| 4 | `POST /api/iac/$S/generate` | deployable | sha256 of the generated Compose |
| 5 | `GET /api/deploy/$S/preflight` | every gate it reports passes | the preflight verdicts as returned (bridge, template, pool, capacity). This is not evidence about the VM that step 6 creates. |
| 6 | `POST /api/deploy/$S/up` `{"test_approved": true}`; watch `/api/deploy/$S/events` with the session | `ok: true`, `state: running`, `flag.state: planted`, `flag.placement_verified: true`; stage `flag` ends `ok` | from the answer: VMID, `generation_id`, Compose digests, the isolation verdict of this VM as the real `up` reports it, `flag.round_id`. From `auth.db` table `flag_rounds` (read-only): `nonce_sha256` (a digest), `compose_sha256`, `ir_version`, `verified_at`, `plant_count`. From `<reservation db>.flagops` table `pve_flag_operations` (read-only): the plant's `operation_id`, `state = done`, `resolution`. **These show what the application says about its own write and read-back. They are not independent evidence of the row in the guest: see 6b.** |
| 6b | Independent read-back of the real PostgreSQL row, with the read-only guest/database check agreed in pre-condition 11. The comparison is made in process memory. | exit status 0, and the value read equals the round's flag | **only**: the exit status, the boolean "equal", the target container identity and a digest that identifies the row. Never the flag or the text that was read: not on a command line, not in shell history, not in an SQL log, not in an evidence file. If no safe method was agreed, write: "only the application's own read-back was verified; the database row was not verified independently", and do not report the run as a full live verification. |
| 7 | `GET /api/instructor/exercises/$S/flag` | one round, `state: planted`, `placement_verified: true`, `acquisition_verified: null` | `round_id`, `state`, `verified_at`, `plant_count` |
| 8 | Secrecy check: `GET /api/deploy/$S/records`, the events replay, the PVE request journal, `POST /api/poc/$S/export` + download as instructor, the same export and plan routes **without** a session | no flag, no key and no placement in records, progress, journal and API errors. Without a session the plan, IaC, record and export routes answer 403; that expectation holds because step 3 showed a `planted` exercise (for a scenario without an exercise those routes only filter the placement out of JSON). A stored export ZIP is refused by what it contains. | per surface: "searched, not found"; the 403 answers |
| 9 | Scoring | not run | "correct / wrong / old flag: not verified live; offline doubles pass" |
| 10 | `POST /api/deploy/$S/reset` `{"test_approved": true}` | during the reset the round is void (not `planted`); afterwards `ok: true`, `flag.round_id` unchanged, `flag.state: planted` | before: the round's state while the reset runs. After: same `round_id`, `plant_count` one higher, new `verified_at` |
| 11 | Controlled failure, only on this disposable worker, only with the method fixed in pre-condition 10 | the deployment stays running; the flag is `failed` or `unknown`, never `planted` | the flag state and reason code; that no guard was relaxed to cause it; that the safe way back was taken. If it was not run: "controlled failure: not verified". Do not report the failure path as passed. |
| 12 | `POST /api/deploy/$S/down` | `ok: true`, `state: stopped` | the teardown proof of §3.1 |

### 3.1 Teardown is proven by these four facts, never by a status code

After step 12, and again at the end of step 13, check all four. The run is not finished until all four hold:

1. the worker VM of this run no longer exists on the farm, and every other VM is as before;
2. its reservation is cleared;
3. the flag round has `ended_at` (`GET /api/instructor/exercises/$S/flag`, or `flag_rounds` read-only);
4. the deployment is recorded as stopped (`GET /api/deploy/$S/status` and the records).

### 3.2 Step 13: only if step 12 is refused because of an unresolved flag operation

A 200 from the recovery route does **not** mean the lab was torn down. Read `removed` in the answer.

| # | Call | What the answer means | Then |
| --- | --- | --- | --- |
| 13a | `GET /api/instructor/flag-operations` | the operations that block the lab | record the operation id; record its VMID, reservation generation and creation-nonce **digest** from `<reservation db>.flagops` (read-only) and compare them with what step 6 recorded for this run's worker |
| 13b | `POST /api/instructor/flag-operations/{id}/recover` `{}` (no teardown) | **200 with `removed: false`**: the guest command was proven finished and the operation no longer blocks. Nothing was removed: the VM, the deployment and the round are still there. | **send `POST /api/deploy/$S/down` again** (step 12) and check §3.1 |
| | | **409 `not_released`**: no proof that the command finished | go to 13c only after the check below; do not send `destroy` as a reflex |
| 13c | Before any `{"destroy": true}`: confirm that the operation's VMID, generation and creation-nonce digest are those of this run's worker (13a), and that an audit intent can be written. Then `POST .../recover` `{"destroy": true}`. The backend removes only a VM that it can prove is the operation's own. | **200 with `removed: true`**: the VM is gone and the records were re-read as closed | check §3.1 all the same |
| | | **503 `recovery_not_finished` with `remaining`**: the VM is gone but something is still open | send the same request again until 200, then check §3.1 |
| | | **409** (`not_the_operations_vm`, `removal_not_confirmed`, `no_proof`): nothing was removed | stop; use the manual procedure of pre-condition 9 |

Record for step 13: the audit rows in `auth.db` table `flag_audit` (the `intent` row is written before the
action), the operation id, the proof of release, and the four facts of §3.1. In no branch is a 200 alone the
end of the run.

Keep the evidence as `auto-flag-planting-review.md` §7.2 asks: redacted, and enough to show the write, the
exact read-back, the controlled failure and the teardown of only this run's resources.

## 4. Stop at once when

- the approval or the placement digest does not match, or the placement is not the PostgreSQL row profile;
- any ownership, pool, protected-VMID, isolation or capacity evidence is missing;
- the guest identity, stdin, or the exact read-back cannot be shown; the round is not `planted`; a write or
  read fails; or the state is `unknown`;
- the flag, the key or the exact location appears in a record, an event, a ZIP or an API answer that can be reached;
- a void marker or an audit intent cannot be written;
- an unresolved operation has neither "process exited and no marker found" nor "its own VM is gone" as positive proof;
- the reset changed the `round_id`;
- the teardown cannot show that only the original VM instance was removed, or the round, the deployment or
  the reservation is not closed.

After a stop, use only the approved, audited recovery for the same VM instance (step 13, or the manual
procedure of pre-condition 9). Never lift a guard by hand in place of proof.

## 5. What to report afterwards

Only this path: "instructor deploy, PostgreSQL synthetic row, one zero-NIC worker: write, read-back, reset,
teardown". Say whether the read-back was verified independently (step 6b) or only by the application. State
separately what was not run: live scoring, a student reaching the flag, the controlled failure if it was
skipped, Kali, the FILE profile, MySQL, MariaDB, local Docker.

## 6. Open before any student use

A GO for this run is not a GO for students. Before a student account is allowed, each of these is done and
verified on its own:

1. **Location masking.** Text that says where the flag is can still be stored: the lookup of the scenario's
   placement words swallows a read error and then only fixed patterns apply; a free sentence without known
   words, and a single structured field value, are kept as they are. Change to safe codes only, or refuse to
   store when the placement context cannot be read. Also to be checked for students: the plan JSON of a
   scenario without an exercise (placement filtered, the rest visible), the open topology-approve route, and
   the missing general approval gate on student lab start.
2. **Live scoring.** With a real student lab: own flag, another student's flag, the instructor's flag and an
   old round's flag; a correct and a wrong submission; the rate limit; a reset that keeps the round; stop and
   start that opens a new round. In this run all three scoring results are "not verified live".
3. **Live acquisition from the student's side.** That a student can actually reach the flag over the
   approved path, and that it was planted in the Target the student attacks; per profile in use (PostgreSQL
   row, other databases, FILE, Kali), each on the real system.
4. **A student lab stuck in `stopping` in the same API process.** If the background teardown of a lab that is
   already `stopping` is never dispatched or is lost while the API keeps running, the recovery route now
   correctly answers 503, but nothing runs the teardown again: the recovery leaves a `stopping` lab alone, the
   sweep of the same process does not treat it as left behind, and the cleanup retry accepts only
   `teardown_failed`. The lab keeps its capacity. A safe retry bound to the same VM instance, or a manual
   reconciliation procedure, is needed; editing the row by hand is not one.
