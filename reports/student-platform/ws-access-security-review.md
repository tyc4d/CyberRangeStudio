# Security review gate — training access layer (commit f7a11b8)

Reviewer: worker `sp-access-review` (Claude Code), 2026-12-04. Read + test only; no product code changed.
Scope: `pve_access.py`, `proxmox.py` (training branches), `manager.py`, `pve_client.py`, `infra/templates/access/`,
`test_training_access.py`, `ws-access-design.md`, `ws-access-ops.md`.

## VERDICT: BLOCK (fix F1 + F2, and settle F5 and F6, before merge or enable)

I found no path for a **target** to reach the access bridge, the host LAN, the PVE management plane, the internet,
or another student's lab while the design's layers hold. The topology as rendered is sound. The blocking items are a
key/IP lifecycle bug that breaks a stated invariant (F1), a multi-instance design gap (F5), weak readbacks in the
isolation proof (F2, F3), and a layer that is silently absent after any unmanaged reboot (F6).
**Layer 4 (PVE per-VM firewall) has never been run on the farm.** Every escape argument ends at this layer, so the
live J2 probes in ops §8 must pass before training is enabled anywhere.

Test run (venv python, PYTHONPATH as given, `pytest app ../../tests/unit` from `apps/api`): **680 passed, 2 failed**.
The 2 failures are the known `test_local_compose_integration.py` fixture failures, the same as the commit claims.
Proof tests: `apps/api/app/deploy/backends/test_training_access_review.py`, **16 tests, all FAIL on f7a11b8**.
Each test asserts the behaviour the design claims.
I did not re-run `infra/templates/access/selftest.sh` (it builds images over the network). I reviewed its cases by reading them.

## Findings, ranked

### F1 — MEDIUM, BLOCKING: a failed training deploy on a reused VMID deletes another worker's unconfirmed lease
`proxmox.py:777-778` (except path) → `_release_lease(..., bastion_published=False)` (`proxmox.py:1594-1603`).
`allocate_lease` raises at `pve_access.py:226` when the VMID already has a lease row. The handler then "releases"
that row and assumes the bastion never had the key. But that row belongs to the **previous** worker at this VMID.
- Trigger (realistic: `_next_vmid` returns the lowest free VMID, so the same VMID comes back at once):
  (a) `down()` runs while the bastion is unreachable, so the lease stays `revoke_pending` and the bastion still holds the key; or
  (b) `reap_orphans` destroys a training worker. The reaper never touches leases, so the lease stays `active` and the bastion still holds the key.
  The next training deploy gets that VMID. `allocate_lease` raises, and the handler deletes the old lease
  (`bastion_had_key: False` is false). The old IP is free again. The next training deploy receives that IP
  while the bastion may still have `permitopen="<IP>:2222"` for the old student's key, which can be valid for up to 72 h.
- Effect: the property "IP stays reserved until the bastion confirms" is broken. The old key can open a channel to the
  new lab's jump sshd (pre-auth only, because the jump's file holds only the new key) until the next successful
  `_sync_bastion`. If that sync fails, the old key stays on the bastion. Also a DoS: the first training deploy after
  every unconfirmed revocation fails.
- Proof: `test_vmid_collision_never_frees_another_workers_unconfirmed_lease[revoke_pending|active]`,
  `test_freed_address_is_reissued_while_old_key_was_never_revoked`.
- Fix: release only a lease this call created (track `lease_created`). Skip VMIDs that hold any lease in `_next_vmid`,
  or treat such a VMID as a pre-clone refusal that does not touch the row.

### F5 — MEDIUM, BLOCKING if more than one reservation DB may enable training
The lease pool and the bastion file contents come from **one** reservation DB (`pve_access.py:227`, `proxmox.py:1557`).
The access bridge and bastion 900002 are farm-wide. This project already runs several DBs (`.pve-live`, `.data-demo`),
and ops §8 tells the first live test to use a new DB.
- Two instances with training on both lease `10.99.0.3`. Each PVE ipfilter allows its own copy, so both VMs answer
  ARP for the same address. A student's `permitopen` can land on **another lab's** jump sshd (pre-auth). Each
  instance's full-file bastion rewrite also deletes the other instance's student keys.
- Proof: `test_two_api_instances_never_lease_the_same_access_ip`.
- Fix: allow exactly one training instance (store an owner token in the bastion file header and refuse on mismatch),
  or derive used IPs from the farm (`access_ip` of all owned pool members) and rewrite only this instance's lines.

### F2 — LOW-MEDIUM, BLOCKING (cheap fix): the T8 readback of the only multi-homed container is spelling-sensitive and incomplete
`pve_access.py:453` checks `cap_add ∩ {NET_ADMIN, NET_RAW, SYS_ADMIN}` literally. Docker accepts `ALL`,
`CAP_NET_ADMIN` and lowercase names, and all of them pass. The readback also never checks `no-new-privileges`,
`sysctls net.ipv4.ip_forward=0`, `volumes`, `pid`, `devices` or `userns_mode` on cr-jump. Layer 2 of the containment
argument rests on these settings.
- Proof: `test_jump_readback_rejects_any_spelling_of_network_privilege[ALL|CAP_NET_ADMIN|net_admin|CAP_SYS_ADMIN|net_raw]`,
  `test_isolation_report_fails_for_a_jump_with_cap_add_all` (a full `isolation_report` returns **isolated: true** with
  `cap_add: [ALL]`), `test_jump_readback_requires_no_new_privileges_and_ip_forward_off`.
- Fix: compare the cr-jump service against the exact rendered spec, as an allowlist (cap_add set equality, security_opt,
  sysctls, the single volume, no pid/ipc/devices/userns/privileged). Better still, also check `docker inspect` HostConfig.

### F6 — MEDIUM (ops/enable gate): guest nftables (layer 3) is non-persistent; it is not only a "boot window"
nft is applied only by `up` and `reset` (`proxmox.py:1368`). After **any** reboot the platform did not drive (PVE host
reboot, guest crash, OOM, a reboot by guest root), the table is gone and cr-jump restarts (`restart: unless-stopped`,
`pve_access.py:355`). Nothing re-applies the table or re-checks it until the next guarded `guest_exec`/`reset`.
Layer 4 still holds, but for the rest of the lab the design runs on one layer, and that layer is not live-proven.
- Fix: make the ops §5.4 systemd unit **mandatory** (not "建議"), and make training preflight or isolation prove it is
  enabled in the template.

### F3 — LOW: the nft readback (T7) counts drops; it does not verify the ruleset
`pve_access.py:407-426` passes when ≥4 rules contain `drop` and name the interface. An `oifname <iface> accept` placed
before the drops also passes. Only guest root can do this, and layer 4 still holds, but T7 claims more than it proves.
- Proof: `test_nft_readback_rejects_an_accept_rule_ahead_of_the_access_nic_drops`.
- Fix: compare the normalized `nft -j list table` against the rendered ruleset (rules, order, policies, priorities).

### F4 — LOW (defense in depth): target privilege surface is not re-proved in training mode
`_normalize_compose` and `compose_errors` (`pve_access.py:463`) reject only ports, network_mode and privileged.
A target with a `docker.sock` volume, `pid: host`, `cap_add: SYS_ADMIN` or `devices` passes. Such a target reaches VM
root, which removes layers 1-3; that also exposes the student's TOFU jump session to MITM. Today the IaC generator
(`app/iac/generator.py:1054-1070`) blocks all of these upstream, but `ProxmoxBackend.up` trusts its input.
- Proof: `test_training_readback_rejects_a_target_that_can_reach_vm_root[...]` (4 cases).
- Fix: apply the generator's forbidden-key and cap allowlist inside `training_compose`, `compose_errors`, or both.

### Informational (no merge block)
- T6 checks only the IPv4 default route (`proxmox.py:1456`). IPv6 is covered by the inet nft table, `ndp=0` and policy DROP.
- `training_preflight` does not read the bastion's NIC or firewall config, and does not check for foreign taps on the
  access bridge. Bastion hardening is an ops item only. A NATing or forwarding bastion would expose every jump sshd pre-auth to the LAN.
- Setting `CR_PVE_TRAINING_ENABLED=false` is not a kill switch. Running labs stay reachable, and `down` then cannot sync
  the bastion (`_training_settings` raises, which is caught), so keys stay on the bastion until expiry.
- "No forwarding" on the jump is not a security boundary: `ssh jump nc <target> <port>` gives stdio pivots (ncat and socat are in the image).
  Students can always bridge their own session. This is the product decision in design §Decisions 4.
- The `ssh_config` does not pin bastion or jump host keys (TOFU).
- `_training_settings()` leaves `client.access` set on the client for good. This does not matter today, because the manager builds a new backend for each call.

## Gate questions — answers
1. **Targets** stay `internal: true` + `gateway_mode_ipv4: isolated`. `training_compose` refuses ports, network_mode,
   non-internal or non-isolated networks, and the reserved `cr-jump`/`cr-access` names. T9 re-checks Docker networks and
   access-network membership (only cr-jump). No target path found. (F4 is a privilege gap, not a network path.)
2. **cr-jump as router**: the rendered spec has no NET_ADMIN/NET_RAW/SYS_ADMIN, has no-new-privileges and
   ip_forward=0. A userspace relay still hits the guest nft `oifname <iface>` drop for new flows, plus PVE policy_out
   DROP. The guest nft as rendered is correct: input from the access iface and cr-acc0 is dropped; forward allows only
   DNAT'ed 2222→22 into cr-acc0; outbound allows only established and related traffic. The readbacks are weak (F2, F3).
3. **PVE firewall**: options, the single rule and ipfilter are written while the VM is stopped and read back exactly.
   On paper this holds against guest root. Cross-student traffic is blocked by policy_out DROP plus ipfilter, **except
   duplicate IPs across instances (F5)**. **Not live-verified**, including the case where the node firewall is disabled per ops §3.
4. **Analysis path is unchanged.** The default `up`/`do_up` call is identical. `isolation_report` dispatches only on the
   description marker that the backend writes. The analysis branch, `_normalize_compose`, the zero-NIC reset rule and the
   guest_exec gate are unchanged. The base guard is widened only for read-only GET of `900002/config|status/current`.
   Training write branches need `client.access` (set only by training calls) plus per-call proof.
5. **Key lifecycle**: `restrict`, `port-forwarding`, `permitopen="<own IP>:2222"` and `expiry-time` are rendered
   correctly, and revocation runs before shutdown. The IP-hold invariant is broken by **F1**, and across instances by **F5**.
   Sessions that are already open survive revocation until the VM is destroyed (documented).
6. **isolation_report training branch**: a second NIC fails, a non-isolated target network fails, and a missing or
   mismatched nonce fails (`not held_nonce`). These are correct, but T7/T8 can be fooled (F2, F3).

---

## Round 2 — re-review of 6157f42 (agent/sp-access), 2026-12-04

### VERDICT: PASS — safe to merge, but do not enable until the live layer-4 test in ops §8 passes (plus R2-1 below)

- Suite (`pytest app ../../tests/unit` from `apps/api`): **704 passed, 2 failed**. The 2 failures are the known
  `test_local_compose_integration.py` fixture failures.
- Proof tests: **16/16 pass**. `test_training_access_review.py` is byte-identical to e24cf04 (`git diff e24cf04 6157f42` on that file is empty).

### Each finding is really fixed (I read the code, not only the tests)
- **F1**: `_up_locked` passes the leased VMIDs to `_next_vmid(exclude=...)`. If a leased VMID still comes back, the call
  returns `reservation_conflict` and leaves the lease alone. The error path releases a lease only when `lease_created`
  is true. A lease is deleted only by a `_sync_bastion` that passes two checks: the sha256 of this instance's own file
  matches, and a fresh `cr-bastion-keys` read shows no `permitopen` for that IP from any instance. The other route is
  `_drop_lease_if_worker_gone` after such a confirmed sync. A never-published lease from this same call still frees without a sync, which is correct.
- **F5**: a farm-global registry (`BEGIN EXCLUSIVE`, always locked after the instance DB, so there is no lock cycle)
  plus live farm evidence: `access_ip` and `ipconfig0` of every pool worker from any instance, and every `permitopen`
  on the bastion. Key files are per instance (`keys.d/<owner>.keys`), and sshd reads their union through `AuthorizedKeysCommand`.
  The client guard accepts only that path shape and three fixed argv commands (`mv -f`, `sha256sum`, the key-list script).
  No shell runs, so there is no injection.
- **F2**: the compose spec is an exact allowlist. The runtime `docker inspect .HostConfig` must also match: caps
  normalized for `ALL`, `CAP_` and lowercase; no-new-privileges; ip_forward=0; exactly one read-only bind; exact
  PortBindings; no host namespaces. **I checked it against real Docker 29 output:** the correct jump gives `[]`, and `CAP_ALL` is rejected.
- **F3**: `nft_errors` now requires the listing to equal the rendered rules: exact rule order, chain type, hook,
  priority, policy and family, with no extra objects.
- **F4**: `target_privilege_errors` runs both at plan time (`training_compose`) and at readback. It rejects privileged,
  host namespaces, volumes, devices, caps outside the generator allowlist, and unconfined profiles.
- **F6**: nft is applied through `cr-access-nft.service` (`Before=docker.service`, `RequiredBy=docker.service`, a oneshot
  with `RemainAfterExit`). The readback requires the unit to be enabled and active, ordered before Docker, and running the
  right ExecStart. If the unit is missing, `systemctl restart` fails, so it fails closed.

### Re-attack: no new escape path. Analysis mode is still unchanged.
The only analysis-visible edits are `_next_vmid(exclude=frozenset())` (same default behaviour) and
`_drop_lease_if_worker_gone` (training leases only). The analysis isolation branch, the normaliser, the zero-NIC
reset rule and the base client guard are unchanged in this round.

### Remaining non-blocking items
- **R2-1 (functional, verify in the first live run): bastion logins may fail closed.** `AuthorizedKeysCommandUser cr-keys`
  must read `keys.d/*.keys`. Those files are created by QGA `file-write` and then `mv`'d. qemu-ga normally creates files as
  root with mode 0600, so `cr-keys` would get "permission denied" and every student would be refused. The platform's own
  root-run readback would still pass, so deploys would report success. The selftest hides this because it `chmod 644`s the
  files. Fix: allowlist a fixed `chmod 0644 <own staged file>` before the `mv`, or check readability as `cr-keys`.
- **R2-2 (nit):** jump sysctls are checked only for `net.ipv4.ip_forward`. An extra `net.ipv4.conf.all.forwarding=1`
  passes both readbacks (checked on real HostConfig). Today only our code writes this, and layers 3 and 4 still block
  egress. Fix: require Sysctls to equal exactly `{net.ipv4.ip_forward: "0"}`.
- **R2-3 (ops):** only convention makes `CR_PVE_ACCESS_REGISTRY` shared (the code checks only that the path is absolute).
  Instances on different hosts fall back to farm evidence, which can race between two near-simultaneous allocations.
  Rule: one host, one registry file.
- **R2-4 (nit):** `_bastion_exec` ignores QGA `out-truncated`. A truncated key list makes `farm_used` and `still_keyed`
  smaller. Own-file checksum confirmation and the registry still prevent a wrong release.
- Unchanged: **layer 4 (the PVE per-VM firewall) has still never run on the farm.** The ops §8 J2 probes must pass before training is enabled.
