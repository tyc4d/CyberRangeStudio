# Runbook: one live acceptance of automatic flag planting

For the Lead. Scope and conditions are those of the sixth review (`auto-flag-impl-review.md`, section
「複審 c2ab0f5」) and of `auto-flag-planting-review.md` §7.2. This file adds no claim of its own: nothing in it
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

1. Product authorisation is recorded. `docs/approved-scope.md` has no entry for this feature yet; the Lead
   confirms the scope there first.
2. The API runs `agent/auto-flag` at the reviewed commit or later, and only this one API process uses the farm:
   no older API version, no other farm writer, no background rebuild, no out-of-band change on PVE during the run.
3. Accounts: instructor account(s) only. No student account and no student session exists. Records and
   journals are readable by the person running the acceptance only. (Location masking is by pattern and
   context; this condition is what makes that acceptable for this run.)
4. One operator. Plan, approval, Compose and the control plane are frozen for the duration.
5. The scenario's teaching plan has a personal-data objective whose store is PostgreSQL, so that the placement
   is `postgres-synthetic-row-v1` on that host. A plan that yields the file profile is out of scope: stop.
6. The farm passes its existing gates: quota, capacity, pool `cr-range`, worker VMID range, protected VMIDs
   untouched, node-wide egress scan, isolation preflight. No NIC, port, mount or privilege is added; D6 is not
   touched; no bridge, ACL, template or existing VM is changed.
7. The marker and lock files are on one host and a local file system (the data directory, see §2).
8. Checked beforehand **with a value that is not a secret**: QGA accepts stdin (`input-data`) for a guest
   command; `docker compose ps -q`, `docker inspect --format`, `docker exec -i -e`, `/usr/bin/timeout` and
   `sha256sum` exist in the worker; the PostgreSQL image has `psql` and accepts the session settings that
   switch statement logging off; the `/proc` scan runs as root in the worker and answers `gone <n>`.
9. A manual reconciliation procedure exists for the case "an operation has no process id and the VM is not
   provably its own": the API then keeps the block and the capacity on purpose. That procedure identifies and
   removes the **original** instance by hand. It never deletes an operation row, never changes a deadline and
   never reuses the VMID.

## 2. Environment

Set for the API process (values for secrets come from `.env`, never from this file):

| Variable | Value |
| --- | --- |
| `CR_DEPLOY_BACKEND` | `proxmox` |
| `CR_PVE_MODE` | `live` |
| `CR_PVE_LIVE_ENABLED` | `true` |
| `CR_PVE_URL`, `CR_PVE_FINGERPRINT`, `CR_PVE_TOKEN_ID`, `CR_PVE_TOKEN_SECRET` | the approved endpoint, pinned fingerprint and runtime token |
| `CR_PVE_RESERVATION_DB` | an **absolute** path, set explicitly; live mode refuses to start without it or with a relative path. The flag-operation records are in the file beside it: `<that path>.flagops`. |
| `CR_DATA_DIR` | the data directory of this run, on a local file system. It holds `auth.db` (exercises, flag rounds, audit), `flag-keys.json` (0600) and `flag-void/` (void markers and their lock file). |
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
| 3 | `GET /api/instructor/exercises` | the scenario's exercise with `flag_source: planted`, `plan_flag.approved: true` | exercise `revision`, `flag_source` |
| 4 | `POST /api/iac/$S/generate` | deployable | sha256 of the generated Compose |
| 5 | `GET /api/deploy/$S/preflight` | every gate passes | the preflight verdicts (quota, capacity, pool, isolation) |
| 6 | `POST /api/deploy/$S/up` `{"test_approved": true}`; watch `/api/deploy/$S/events` with the session | `ok: true`, `state: running`, `flag.state: planted`, `flag.placement_verified: true`; stage `flag` ends `ok` | from the answer: VMID, `generation_id`, Compose digests, isolation verdict, `flag.round_id`. From `auth.db` table `flag_rounds` (read-only): `nonce_sha256` (a digest), `compose_sha256`, `ir_version`, `verified_at`, `plant_count`. From `<reservation db>.flagops` table `pve_flag_operations` (read-only): the plant's `operation_id`, `state = done`, `resolution`. The exit status of the guest write and read-back and the **boolean** "read-back equals flag" are what `planted` + `placement_verified` stand for; do not copy the flag or the read-back text. |
| 7 | `GET /api/instructor/exercises/$S/flag` | one round, `state: planted`, `placement_verified: true`, `acquisition_verified: null` | `round_id`, `state`, `verified_at`, `plant_count` |
| 8 | Secrecy check: `GET /api/deploy/$S/records`, the events replay, the PVE request journal, `POST /api/poc/$S/export` + download as instructor, the same export and plan routes **without** a session | no flag, no key and no placement in records, progress, journal and API errors; without a session the plan, IaC, record and export routes answer 403 | per surface: "searched, not found"; the 403 answers |
| 9 | Scoring | not run | "correct / wrong / old flag: not verified live; offline doubles pass" |
| 10 | `POST /api/deploy/$S/reset` `{"test_approved": true}` | during the reset the round is void (not `planted`); afterwards `ok: true`, `flag.round_id` unchanged, `flag.state: planted` | before: the round's state while the reset runs. After: same `round_id`, `plant_count` one higher, new `verified_at` |
| 11 | Controlled failure, only on this disposable worker, only if a safe way was agreed beforehand | the deployment stays running; the flag is `failed` or `unknown`, never `planted` | the flag state and reason code; that no guard was relaxed to cause it |
| 12 | `POST /api/deploy/$S/down` | `ok: true`, `state: stopped` | that the worker VM no longer exists on the farm, the reservation is gone, the round has `ended_at`, the deployment record is `stopped`, and every other VM is as before |
| 13 | Only if step 12 is refused for an unresolved flag operation: `GET /api/instructor/flag-operations`, then `POST /api/instructor/flag-operations/{id}/recover` (first `{}`, then `{"destroy": true}` if there is no proof) | 200 only when everything is closed; 503 with `remaining` otherwise: send the same request again | the audit rows in `auth.db` table `flag_audit` (the `intent` row is written before the action), the operation id, the proof of release, that the original VM is absent, `ended_at`, deployment stopped, reservation cleared |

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

Only this path: "instructor deploy, PostgreSQL synthetic row, one zero-NIC worker: write, exact read-back,
reset, teardown". State separately what was not run: live scoring, a student reaching the flag, Kali, the
FILE profile, MySQL, MariaDB, local Docker. Before any student account is allowed: fix the location masking
(codes only, or refuse to store free text when the placement context cannot be read).
