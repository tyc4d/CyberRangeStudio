# PVE teardown orphan fix (branch agent/sp-teardown-fix)

## Root cause
`_down_locked` (reservation path) was already verified: shutdown → poll stopped → nonce-bound
delete → exact qmdestroy UPID → pool absence + free VMID. The leak was elsewhere:

- `manager.do_down` → `recover_down` returned `not_found` whenever **this instance's** reservation DB
  had no row for the scenario, and the manager then recorded `down/stopped ok:true` **without looking at
  the farm**. Triggers: a second API instance / different data dir or reservation DB, a lost row, or a
  scenario whose last record is already `down/stopped`. The VM keeps running.
- No reaper existed for owned workers without a reservation.
- Demo records (read-only look at `.data-demo/deployments.db`, rows 7–10, 2026-11-17) match the observed
  symptom: `scn_7ce…` down removed 900101 correctly; the still-running 900100 belonged to `scn_286e…`
  (never downed) and was removed only by a down on that owning scenario.
- Graceful shutdown had no hard-stop fallback (only a 180 s poll, then error).

## Changes
- `pve_backend_meta.reservation_owner`: random 128-bit token per reservation DB; written into each new
  worker's description. Reaping only touches VMs carrying **this** DB's token, so a test/second instance
  can never destroy the demo's (or any other instance's) workers. Legacy VMs without a token are report-only.
- `recover_down` "no reservation" path now scans cr-range (900100–900999, protected VMIDs skipped) for
  workers with full ownership proof (tags + description + backend_instance + 12-hex nonce) for that scenario:
  - none → `not_found` (unchanged);
  - ours → shutdown+destroy bound to the scanned `creation_nonce` (shutdown + delete both re-verify
    ownership and nonce), verified absent → `removed`, `recovered_orphan: true`;
  - not ours / other host / PVE unreadable / cleanup unverified → `uncertain`, manager reports **failed**,
    never `stopped`.
- `reap_orphans(apply=False)` + CLI `python -m app.deploy.pve_reaper [--apply]` (dry-run default) under the
  placement lock; reports orphans / not_ours / reserved / unowned; idempotent.
- Shutdown sends `forceStop=1, timeout=90` (PVE hard-stops after 90 s); status is then polled; on timeout a
  clear error, no delete, reservation kept. Client guard: `status/shutdown` accepts only
  `forceStop=1` + int timeout 1–300 (no new endpoints; protected/out-of-range VMIDs still refused).

## Tests
- `pytest apps/api/app/deploy/backends/`: **100 passed** (72 existing + 28 new in `test_teardown_reaper.py`).
- `pytest apps/api/app tests/unit`: 588 passed, 2 failed — `test_local_compose_integration.py` (local Docker);
  same 2 fail on unmodified HEAD (checked with stash), unrelated.

## Live farm evidence (isolated: `.pve-sp/reservations.db`, `.data-sp*`; demo DBs unchanged, mtime 2026-11-19)
Files in `docs/qa/evidence/pve-teardown-fix/`.
1. Repro on **old code (HEAD)**: deploy 900100, reservation row absent, fresh data dir → down HTTP 200
   `state=stopped ok=true`, pool `[[900100,"running"]]` (`live-3`).
2. **Fixed code**, same call → `removed, recovered_orphan`, pool `[]` (`live-4`).
3. Reaper: own orphan 900100 + legacy (old-code, no token) 900101 → dry-run lists both correctly; `--apply`
   reaped only 900100, 900101 untouched; second apply no-op (`live-6a/6b`).
4. Down on the legacy scenario without reservation → HTTP 503 failed, VM untouched (`live-7`); after restoring
   its row, normal down removed it (`live-8`).
5. 3 sequential deploy+down cycles: each VM gone after down (`live-9-seq.jsonl`).
6. 3 concurrent cycles (overlapping, 2 VMs live at once): all removed (`live-10-par*.json`).
7. Final: cr-range = template 900000 only; 0 reservations; reaper dry-run empty.

Note: `.pve-sp/`, `.data-sp*/` are local test state — do not commit.
