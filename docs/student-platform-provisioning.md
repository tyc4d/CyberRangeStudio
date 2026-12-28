# Student platform — Phase 4: per-student lab provisioning

Branch `agent/sp-provision` (off `agent/student-platform`). Plan: `~/.claude/plans/modular-toasting-gizmo.md` §3.

> **Superseded access model (branch `agent/sp-webterm`).** Real SSH was dropped. Labs now use the backend's
> **default analysis mode** (zero-NIC worker, `up()` without `deploy_mode`), and students work in an
> **in-browser terminal**: `POST /api/student/lab/exec {command}` → `provisioning.exec_in_lab` →
> `ProxmoxBackend.guest_exec(scenario, vmid, host_id=lab-s<id>, ["/bin/sh","-lc",cmd], timeout=30)` over QGA.
> guest_exec rechecks the active reservation, ownership and verified isolation on every call. Limits: command
> ≤ 4096 chars, stdout/stderr ≤ 64 KiB each, one command at a time per lab (`exec_busy`), bounded wait for the backend
> lock (`lab_busy`), timeout → `exec_timeout`. `GET /api/student/lab/key`, the `connection{...}` view, key handling,
> the bastion settings and `CR_PVE_TRAINING_ENABLED` are no longer used; service needs only
> `CR_DEPLOY_BACKEND=proxmox` + `CR_PVE_MODE=live`. `lab_view` adds `terminal_ready`. The access-layer code
> (`pve_access.py`, `infra/templates/access/**`, `cr-access-nft.service`) stays in the repo, dormant. No PVE host
> change is needed. The SSH/bastion/key sections below describe the earlier design only.

## What it does

Each logged-in student starts their **own** training-mode lab for their assigned scenario. Many students run labs
at the same time, up to `CR_MAX_CONCURRENT_LABS`. Beyond that, starts wait in a FIFO queue (or are rejected).

Code:

| Piece | File |
|---|---|
| Provisioning service (allocation, capacity/queue, lifecycle, sweep) | `apps/api/app/provisioning.py` |
| Student + instructor endpoints | `apps/api/app/routers/student.py` (mounted in `main.py`) |
| Logout teardown hook, `has_live_session` | `apps/api/app/routers/auth.py`, `apps/api/app/store_auth.py` |
| Student UI lab panel | `apps/web/src/pages/StudentPage.tsx`, `lib/api.ts` (`api.student`), i18n `lab.*` |
| Tests (24) | `tests/unit/test_student_labs.py` |

## Reuse, not reinvention

* **VMID and access IP** come from the reviewed `ProxmoxBackend.up(deploy_mode="training")`: the reservation DB
  (`pve_worker_reservations`, PK vmid in 900100–900999, `UNIQUE(scenario_id, host_id)`) under the backend's
  placement lock, and the farm-global access-IP registry (`CR_PVE_ACCESS_REGISTRY`) via `pve_access.allocate_lease`.
* **Per-student isolation of reservations**: each lab uses backend `host_id = lab-s<student_id>`. N students on the
  same scenario hold N distinct reservations; one student can never hold two.
* **Teardown** is `ProxmoxBackend.down` (verified; revokes the bastion key first). `recover_down` is the fallback
  for partial lifecycles. The sweep also runs the owner-token `reap_orphans` (apply unless `CR_LAB_REAPER_APPLY=false`).
* **Isolation re-check** after up: the same `manager._proxmox_isolation_report` used by the analysis deploy path.
* Audit rows go to `deployments.db` as `lab_up` / `lab_down`. They are deliberately **not** `up`/`down`, so student
  labs never change the scenario's analysis-deployment state.

## Ownership record

`labs.db` → `student_labs`: student_id, scenario_id, host_id, state, vmid, access_ip, ssh_port, bastion host/port,
generation_id (backend reservation generation), key fingerprint/expiry, lab_id (random nonce), timestamps.
Partial UNIQUE indexes (live states only): one lab per student; no shared VMID; no shared access IP.

States: `queued → provisioning → ready → stopping → stopped`; failures → `error` (slot freed only after cleanup is
proven) or `teardown_failed` (still counts against capacity; the sweep retries up to 5 times, then it waits for an
operator). The student UI shows `teardown_failed` as "stopping".

## Concurrency model

* Admission is concurrent and atomic (`BEGIN IMMEDIATE` + the unique index): concurrent starts for one student
  produce one lab; capacity is counted in the same transaction.
* **Backend calls are serialized in-process** (`_BACKEND_LOCK`). Reason: `ProxmoxBackend.up` holds an EXCLUSIVE
  SQLite transaction for the whole build (minutes) with a 60 s busy timeout, so a second concurrent caller would fail
  with "database is locked". N students are admitted together, but workers are built one after another.
  Making builds truly parallel needs the backend to release its placement lock during the long clone/compose phase —
  a change to reviewed code, not done here.
* The real primitives were also tested **without** that lock (7 parallel `up` calls straight into the placement lock +
  registry): the 5-worker hard limit holds and all VMIDs and IPs stay distinct.

## Lifecycle

* TTL: `CR_LAB_TTL_SECONDS` (default 7200, 300–86400), counted from ready, never longer than the access-key expiry
  (`CR_PVE_ACCESS_KEY_TTL_HOURS`, default 8 h).
* Logout of the student's **last** live session stops the lab. Session expiry is caught by the sweep.
* Stop during build: the build cannot be interrupted; the lab is torn down as soon as `up` returns. A stop while
  still waiting for the backend creates nothing.
* Sweep (`CR_LAB_SWEEP_SECONDS`, default 60; disable with `CR_LAB_SWEEPER=false`): recovers rows of a previous API
  process, expires TTL, stops labs without a live session, retries failed teardowns, runs the reaper, promotes the queue.
* Private keys live **only in API process memory**, are served only to the owning student
  (`GET /api/student/lab/key`, `Cache-Control: no-store`) and are dropped at stop. After an API restart a running lab
  shows "key not available"; the student stops and restarts it.

## API

| Method | Path | Who | Result |
|---|---|---|---|
| GET | `/api/student/lab` | student | `{state: none\|queued\|provisioning\|ready\|stopping\|error, service_available, queue_position, expires_at, error_code, connection{gateway_host, gateway_port, gateway_user, host, port, username, key_filename, key_fingerprint, key_available, ssh_command, ssh_config}, target_hint{targets}}` |
| POST | `/api/student/lab/start` | student | view; 409 `no_assignment`/`not_ready`, 403 `not_assigned`, 429 `capacity_full`, 503 `service_unavailable` |
| POST | `/api/student/lab/stop` | student | view |
| GET | `/api/student/lab/key` | student | private key file (own ready lab only), else 404 |
| GET | `/api/instructor/labs` | instructor | `{labs: [...no keys...], capacity}` |

The SSH command uses an explicit `ProxyCommand` with the same key for the bastion (`cr@<bastion>`) and the jump box
(`student@<access_ip> -p 2222`). Note: `pve_access.client_ssh_config` (reviewed code) sets `ProxyJump cr@bastion`
without an `IdentityFile` for the bastion hop; the config this service renders adds a `Host cr-bastion` block with it.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `CR_MAX_CONCURRENT_LABS` | 3 | Labs holding a worker at once; clamped to the owner-approved `MAX_WORKER_VMS` (5). 3 matches today's pool memory gate. |
| `CR_LAB_QUEUE` | true | `false` = reject with 429 instead of queueing |
| `CR_LAB_TTL_SECONDS` | 7200 | Lab lifetime from ready |
| `CR_LAB_SWEEP_SECONDS` / `CR_LAB_SWEEPER` | 60 / true | Sweep period / on-off |
| `CR_LAB_REAPER_APPLY` | true | Sweep destroys owner-token orphans (`false` = report only) |
| `CR_PVE_ACCESS_BASTION_HOST` / `_PORT` | — / 22 | LAN name/address students SSH to. **Required**: without it the service refuses to start labs. |

The service is available only with `CR_DEPLOY_BACKEND=proxmox`, `CR_PVE_MODE=live`, `CR_PVE_TRAINING_ENABLED=true`
and a valid bastion host; otherwise `start` answers 503 and the UI says the lab service is not set up.

## Verification done

* `tests/unit/test_student_labs.py` — 24 tests, 5 consecutive green runs: distinct VMIDs/IPs for parallel students
  on one scenario; raw-primitive parallelism; 8 concurrent starts → one lab, one `up`; DB index blocks a second live
  lab; capacity queue FIFO + promotion; reject mode; clamp to 5; TTL → verified down + lease/registry released; TTL ≤
  key expiry; session expiry; logout of last session; stop mid-build; stop while waiting; failed build frees slot;
  failed teardown holds capacity and is retried; API-restart recovery; stopping one student never touches another
  student's worker on the same scenario; reaper apply/report; fail-closed service checks; HTTP roles/401/403, key only
  to its owner, no keys in views or the instructor list.
* Full suite: 734 passed, 2 failed — the same 2 Docker integration failures as the baseline before this change
  (`test_local_compose_integration.py`). All 58 training-access tests pass.
* Web: `tsc --noEmit` clean; `i18n:check` 0 hard-coded strings. Playwright with mocked API: every lab state in zh-TW and
  en at 360/430/1280 px — no horizontal overflow, no page errors.

## Live step that remains (needs the owner's PVE operations)

Not run: no live provisioning was attempted (the farm lacks the access bridge/firewall/bastion). To prove it live:

1. Owner PVE ops from the access-layer workstream: access bridge (e.g. `vmbr991`) + PVE firewall, bastion VM 900002
   with `infra/templates/access/bastion`, `cr-jump` image in the worker template.
2. Env on the API: `CR_DEPLOY_BACKEND=proxmox`, `CR_PVE_MODE=live`, `CR_PVE_LIVE_ENABLED=true`,
   `CR_PVE_TRAINING_ENABLED=true`, `CR_PVE_ACCESS_*` (bridge, subnet, bastion IP, registry), `CR_PVE_ACCESS_BASTION_HOST`,
   `CR_MAX_CONCURRENT_LABS=2` or 3 (pool memory gate allows 3 workers today).
   Use a fresh reservation DB / data dir — never `.pve-live` or `.data-demo`.
3. Instructor: create 2–3 students, assign a generated scenario, then log in as each student (separate browsers) and
   press Start. Expect distinct VMIDs (900100+) and access IPs in `GET /api/instructor/labs`; workers build one after
   another.
4. Each student: download key, `chmod 600`, run the shown command → lands on `cr-jump`, reaches only their own targets.
   Cross-check: student A's key cannot open student B's access IP at the bastion.
5. Stop one lab, let one expire (`CR_LAB_TTL_SECONDS=300`), log one student out → each worker gone from `cr-range`,
   leases/registry rows released, bastion key file updated; `python -m app.deploy.pve_reaper` reports no orphans.

## Known limits

* Builds are sequential (see Concurrency model).
* `manager.do_down` (instructor analysis "stop") on a scenario that also has live student labs calls
  `recover_down(host="worker")`; the backend then answers "reservation belongs to a different host" when no analysis
  worker exists. Student labs are never affected; the instructor message is misleading only.
* The analysis deploy path (`manager.do_up/do_down`) does not take `_BACKEND_LOCK`. An instructor deploy that runs
  while a student lab is building waits on the backend placement lock and can fail after 60 s ("database is locked").
  Any non-`active` reservation (e.g. a lab stuck in `deleting`) blocks every new worker farm-wide, as before.
* Keys do not survive an API restart (by design: never written to disk).
* No instructor stop/extend action and no instructor UI (Phase 5 scope).
