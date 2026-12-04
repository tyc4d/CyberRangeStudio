# Student platform — Phase 3 access layer (training deploy mode): design & containment argument

Branch `agent/sp-access` (uncommitted; Lead commits; **must not merge before the dedicated security review**).
Plan: `~/.claude/plans/modular-toasting-gizmo.md` §4 / §security. Owner runbook: `ws-access-ops.md` (same folder).
Security review: `ws-access-security-review.md` (VERDICT: BLOCK on f7a11b8). The fixes are in the next section; the rest
of this document describes the design as it now stands.

## Security review fixes (round 2)

All 16 proof tests in `test_training_access_review.py` now pass, unmodified. The containment design is unchanged:
these are lifecycle and readback fixes.

| Finding | Fix |
|---|---|
| **F1** VMID reuse freed another worker's unconfirmed lease | `_up_locked` tracks `lease_created`. Cleanup releases **only** a lease that this call created. Training picks its VMID with `_next_vmid(exclude=<every VMID holding a lease>)`. If the candidate still holds a lease, the deploy is refused **before** any reservation or write, and the row is never touched. `delete_lease` deletes only a `revoke_pending` row. It is called only after the bastion **confirmed** the key file by checksum readback, and only when no bastion key of **any** instance still `permitopen`s that address. Until then the IP stays held. |
| **F5** per-DB pool vs farm-global bridge/bastion | (a) **Farm-global IP registry** `CR_PVE_ACCESS_REGISTRY` (SQLite keyed by IP, locked after the instance DB, so there is no lock cycle). It must be shared by every instance; the registry commits before the local lease. (b) **Live farm evidence** at every allocation: the `access_ip`/`ipconfig0` of every `cr-range` worker (any instance), plus every address any bastion key of any instance still opens (read with the bastion's `cr-bastion-keys` command). This covers a misconfigured registry. (c) **Per-instance bastion key files** `/etc/cr-bastion/keys.d/<reservation-owner>.keys`. sshd reads the union via `AuthorizedKeysCommand`. An instance writes only its own file (staging → `mv -f` → `sha256sum` readback). The client guard allows only that path shape and these three fixed commands. Orphan registry rows (crash between commits) are pruned only once the bastion proves the address is unkeyed. |
| **F2** T8 jump readback spelling-sensitive/incomplete | `jump_spec_errors` compares the declared `cr-jump` to the rendered spec as an **allowlist**: capability set equality after normalizing case and the `CAP_` prefix (so `ALL`, `CAP_NET_ADMIN`, `net_admin` fail); `no-new-privileges`; no `unconfined` profiles; `net.ipv4.ip_forward=0`; exactly one read-only bind of the keys file; exact port; no privileged/host namespaces/devices/`volumes_from`. **New runtime check** `jump_hostconfig_errors` on `docker inspect .HostConfig` enforces the same rules against what Docker is actually running. |
| **F3** nft readback counted drops | `nft_errors` now requires the listing to **equal** the rendered ruleset: one table; exactly the 3 chains with filter/hook/prio -10/policy; per chain, the exact ordered rule expressions; any other object (set, map, extra rule or chain) fails. The expected form was captured from a real `nft -f` + `nft -j list` (nftables 1.1.3), and that real listing passes. |
| **F4** target privilege surface | `target_privilege_errors` (mirrors the IaC generator) runs pre-deploy in `training_compose` **and** in the guest readback. It rejects privileged, host `pid/ipc/userns/uts/cgroup/network_mode`, `devices`, `volumes`, `volumes_from`, `device_cgroup_rules`, any cap outside the generator's allowlist (normalized), and `unconfined` security profiles. |
| **F6** non-persistent guest nftables | `infra/templates/access/worker/cr-access-nft.service` is now a **mandatory** template item (ops §5.4). It is enabled, runs before and is `RequiredBy` `docker.service` (a failed load ⇒ no containers), and has `RemainAfterExit`. The platform applies the ruleset by `systemctl restart` of that unit, not by an ad-hoc `nft -f`. Every training readback requires `UnitFileState=enabled`, `ActiveState=active`, `Before` ∋ `docker.service`, and the exact `ExecStart`. Missing ⇒ deploy refused and the VM cleaned up. Analysis workers have no ruleset file, so the unit's condition skips it there. |

**Round 3 (re-review PASS, non-blocking items):**
- **R2-1 (functional)**: qemu-ga writes files as root `0600`, but sshd's `AuthorizedKeysCommandUser cr-keys` must read
  them. Every student login would have failed while deploy reported success. The platform now runs
  `pve_access.bastion_install_commands(owner)` = `chmod 0644 <owner>.keys.new` **before** the atomic `mv` (so the live
  file is never unreadable). It then reads back both the checksum and `stat -c '%a %U:%G'` == `644 root:root`, and fails
  closed otherwise. The guard allowlist is generated from the same functions: chmod exactly `0644` on the instance's
  own staging file, and stat with that exact format on its own live file. The self-test no longer chmods by hand. It
  writes keys as QGA does (root, umask 077) and runs the backend's literal command list. A new negative case
  (rename without chmod ⇒ `Permission denied (publickey)`) proves it would have caught this. Result: **14/14**.
- **R2-2**: the jump sysctl readback (declared and runtime) must now be **exactly** `{net.ipv4.ip_forward: "0"}`. Any extra
  key (e.g. `net.ipv4.conf.all.forwarding=1`) or a missing one fails.
- R2-3 (registry is single-host SQLite) and R2-4 (QGA output truncation on the all-keys listing) are documented as known
  limitations in `ws-access-ops.md` §9. There is no code change for these.
- Tests: **710 passed**, with the same 2 pre-existing fixture failures (602 pre-existing + 92 in `test_training_access.py` + 16/16 review proofs).

Not changed (informational items in the review): setting `CR_PVE_TRAINING_ENABLED=false` is still not a kill switch for
running labs; host keys are TOFU; stdio pivots through the jump are possible by design; IPv6 is covered by the nft
`inet` table, `ndp=0` and the DROP policies.

## TL;DR
- New, explicit **training** deploy mode on the PVE backend. It gives a student real `ssh` into a jump container inside their own lab.
  It is the only code path that lets a worker VM have a NIC. The mode needs **both** `deploy_mode="training"` on the call
  **and** `CR_PVE_TRAINING_ENABLED=true`, plus a full set of `CR_PVE_ACCESS_*` settings. It also needs the owner's one-time
  host setup (access bridge, datacenter firewall, bastion VM). All of this is checked read-only before any clone, and every
  check fails closed.
- **Analysis mode is unchanged**: the default call from `manager.do_up` is byte-identical. `_normalize_compose` and the
  analysis isolation rules are untouched. Any NIC still fails an analysis worker. All 602 pre-existing tests pass unchanged.
- Student path: `ssh` → **bastion VM 900002** (no shell; each key `permitopen`s only its own lab) → worker VM `<lease IP>:2222`
  (DNAT) → **`cr-jump`** container (sshd, student key, no capabilities that touch networking) → the scenario attacker's
  internal lab networks → targets.
- **Targets never change**: they stay `internal: true` + `gateway_mode_ipv4: isolated`, publish no ports, and never touch
  the access network. Training isolation re-proves this from the guest at deploy, reset and every guarded guest exec.
- Live status: **not live-tested.** The farm has none of the prerequisites yet (read-only, 2026-12-04): no access bridge
  (only `vmbr990`), no bastion (pool = `[900000]`), and the token cannot read the datacenter firewall (403, needs
  `Sys.Audit` on `/`). The `cr-jump` image is not in the template. Training preflight refuses until the owner completes
  `ws-access-ops.md`. Verified offline: unit tests, a real nftables apply, real `docker compose config`, and a real
  OpenSSH end-to-end policy test (below).

## What was built

| File | Change |
|---|---|
| `apps/api/app/deploy/backends/pve_access.py` (new) | `AccessSettings` (env, fail-closed `validate`), ephemeral ed25519 keys (`ssh-keygen`, temp dir, private key only in memory), durable IP leases (`pve_access_leases` in the shared reservation DB), jump/bastion `authorized_keys` renderers, `training_compose` (adds `cr-jump` + `cr-access` to an already analysis-normalized Compose), guest nftables ruleset, and pure checkers (`training_nic_errors`, `firewall_errors`, `compose_errors`, `nft_errors`). |
| `apps/api/app/deploy/backends/proxmox.py` | `up(..., deploy_mode="analysis")`; training hooks inside `_up_locked` (each gated `if access is not None`); `training_preflight`; `_configure_training_network` (NIC + per-VM PVE firewall while the clone is stopped, then read-back); `_apply_guest_nft` (maps net0's MAC → guest iface, writes the ruleset, `systemctl restart cr-access-nft.service`); **`isolation_report` training branch** (`_training_isolation_report`); reset gate branch; `down` revokes at the bastion **first**; `_sync_bastion` (rewrites only this instance's `keys.d/<owner>.keys`: staging + `mv -f` + checksum readback; releases only addresses no key of any instance opens); `_farm_used_access_ips`; lease release that never frees an IP while a worker might still hold it. `isolation_report` gained an optional `reservation_db` (the analysis branch ignores it; locked callers pass it to avoid self-deadlock). |
| `apps/api/app/deploy/pve_client.py` | Training-only guard branch `_guard_training_write` / `_training_get_allowed`. It is active only while the backend has attached **valid, enabled** `AccessSettings` to the client (`client.access`), and each write needs its own per-call proof. New client methods: `configure_training_nic`, `request_owned_firewall`, `verify_bastion`, `bastion_write`. Without `client.access` every training endpoint is refused by the unchanged analysis guard. One deliberate base-guard widening: **read-only** `GET` of `qemu/900002/config` and `status/current`, because the bastion will be a `cr-range` pool member and the *existing analysis preflight* reads every member's config (without this, creating the bastion would make analysis preflight fail closed). |
| `apps/api/app/deploy/manager.py` | `do_up(..., deploy_mode="analysis")`. Training is Proxmox-only. The analysis `backend.up(...)` call is kept verbatim. The private key is popped out of the outcome **before** `record()` (never in the audit DB). It is returned once in the response, together with an `ssh_config` snippet when `CR_PVE_ACCESS_BASTION_HOST` is set, and only if the final state is verified `running`. |
| `infra/templates/access/jump/` (new) | `cr-jump` image: Alpine 3.22 + openssh + basic tools; user `student` (key-only); fresh host key per instance (entrypoint); sshd: no root, no password, `AllowUsers student`, **all forwarding off**, `AuthorizedKeysFile /etc/cr-jump/authorized_keys` (bind-mounted read-only). |
| `infra/templates/access/bastion/` (new) | Bastion `sshd_config` (no TTY, `ForceCommand /sbin/nologin`, `AllowTcpForwarding local`, `PermitListen none`, `AllowUsers cr`, keys only via `AuthorizedKeysCommand cr-bastion-keys` = union of `/etc/cr-bastion/keys.d/*.keys`) + a local self-test Dockerfile. `infra/templates/access/worker/cr-access-nft.service` (mandatory template unit, F6). |
| `infra/templates/access/selftest.sh` (new) | Local Docker-only OpenSSH policy test (no PVE). |
| `apps/api/app/deploy/backends/test_training_access.py` (new) | 86 tests (plus the reviewer's 16 in `test_training_access_review.py`). |

No routers, UI, provisioning, TTL scheduler, or scoring were added (other workstreams).

## Topology

```
student laptop ──ssh (key)──► bastion VM 900002  [LAN NIC: sshd :22 | access NIC: 10.99.0.2, no gw]
                                   │ key line: restrict,port-forwarding,permitopen="<lease IP>:2222",expiry-time=…
                                   ▼
             access bridge vmbr991 (no uplink, no host IP)  ── PVE firewall on every NIC ──
                                   │
     worker VM net0 = virtio,bridge=vmbr991,firewall=1 ; ipconfig0 = ip=<lease IP>/24  (NO gateway)
       PVE VM firewall: policy_in=DROP policy_out=DROP ipfilter macfilter; single rule IN tcp/2222 from bastion
       guest nftables `inet cr_access`: only DNAT'ed tcp/2222→cr-acc0:22 forwarded; nothing initiated outward
                                   │ DNAT <lease IP>:2222 → cr-jump:22
                                   ▼
     cr-jump  (networks: cr-access [non-masquerading bridge cr-acc0] + the attacker's lab networks ONLY)
       cap_drop ALL; cap_add CHOWN SETUID SETGID SYS_CHROOT AUDIT_WRITE NET_BIND_SERVICE; no-new-privileges;
       net.ipv4.ip_forward=0; pids/mem/cpu limits; sshd: student key only, no forwarding
                                   │ (internal Docker networks only)
                                   ▼
     targets: internal: true + gateway_mode_ipv4: isolated, no ports, not on cr-access   (unchanged)
```

### Deploy order (training), all in one placement lock
1. Settings validate → analysis `preflight()` → **`training_preflight()`**. This checks that the access bridge exists with
   no port, no IP and is not VLAN-aware; that the datacenter firewall is provably on; and that bastion 900002 is owned
   and running. Any failure returns `preflight_failed` before a clone.
2. Reservation row → ed25519 keypair → **lease** (IP from the pool; `.1` and the bastion are excluded) →
   `training_compose` (adds `cr-jump` only).
3. Clone → owner tags/description (adds `deploy_mode: "training"` and `access_ip`) → **while stopped**: `net0` + `ipconfig0`
   (no `gw`) → per-VM firewall options / ipset / one rule → read everything back (`training_nic_errors`, `firewall_errors`).
4. Start → QGA → write Compose, env, the jump `authorized_keys`, and the nft file → **`systemctl restart cr-access-nft.service` before `compose up`**.
5. `compose up` → **training `isolation_report`** → snapshot → health → this instance's bastion key file rewrite (only now can
   the key reach the lab) → return the private key once.

Any failure after the clone goes through the existing owned-cleanup path. The lease is then released: the IP is freed only
when the bastion has forgotten the key **and** no reservation (possible orphan) can still hold that address.

## `isolation_report` — the training branch

Dispatch: the analysis branch is untouched. Right after `_assert_owned`, a worker whose PVE description carries a
`deploy_mode` key goes to `_training_isolation_report`. Only this backend writes that description, through the guarded
config call. An unknown mode value fails. The training branch then requires **all** of the following (any miss → `isolated: false`):

| # | Check | Source |
|---|---|---|
| T0 | Training enabled + settings valid | env |
| T1 | Durable reservation matches scenario/host **and** its `creation_nonce` equals the VM's | reservation DB vs PVE description |
| T2 | Active lease for this VMID; lease IP == description `access_ip`; same scenario/host | lease table |
| T3 | **Exactly one** `netN` (= `net0`): virtio, bridge == access bridge, `firewall=1`, MAC present, no other options (`tag`, `trunks`, …). `ipconfig*` == exactly `{ipconfig0: ip=<lease>/<prefix>}` (no gw, no second ipconfig) | PVE config |
| T4 | VM firewall options == `enable=1 policy_in=DROP policy_out=DROP ipfilter=1 macfilter=1 dhcp=0 ndp=0 radv=0`; rules == exactly one `IN ACCEPT tcp dport 2222 source <bastion> iface net0`; `ipfilter-net0` == only the lease IP | PVE firewall API |
| T5 | Datacenter firewall `enable=1` (unreadable ⇒ fail) | `/cluster/firewall/options` |
| T6 | VM running; the guest iface whose MAC == net0 MAC: **no default route**; holds exactly the lease IP | QGA `ip -j` |
| T7 | `inet cr_access` listing **equals** the rendered ruleset (table, 3 chains, prio/policy, exact ordered rules), and `cr-access-nft.service` is enabled + active + before `docker.service` with the exact `ExecStart` | QGA `nft -j`, `systemctl show` |
| T8 | Compose **and runtime**: only `cr-jump` is on `cr-access`; `cr-jump` equals its allowlisted spec (normalized cap set, no-new-privileges, ip_forward=0, one read-only keys bind, exact port, no host namespaces/devices); every target passes the privilege allowlist (no ports, volumes, devices, host namespaces, extra caps, unconfined profiles) | QGA `compose config`, `docker inspect .HostConfig` |
| T9 | Docker: every lab network bridge + `Internal` + `gateway_mode_ipv4=isolated` (same rule as analysis); `cr-access` is a non-internal bridge with masquerade **off**, named `cr-acc0`, whose **only** member container is `cr-demo-<scn>-cr-jump` | QGA `docker network inspect` |

Gates: deploy (above), `reset` (`_training_reset_gate`: static T2–T4 before rollback; nft re-applied after start because
nftables state is not in the disk snapshot; full report twice afterwards, as in analysis), and `guest_exec(require_isolation=True)`.
These use the same report, so they are updated only for the training branch.

## Containment argument: "targets cannot escape"

**Claim.** A target container in a training lab has no network path to the access bridge, the host LAN, the PVE
management plane, or the internet. Its exposure is exactly what it has in analysis mode: other containers on its own
internal lab networks, now including `cr-jump` when `cr-jump` shares the attacker's networks.

1. **Target L2/L3 is unchanged.** Targets only join networks that passed the analysis normalizer (`internal: true`,
   `gateway_mode_ipv4: isolated`, no ports, no host networking). `training_compose` refuses scenarios that name
   `cr-jump` / `cr-access`. It also refuses any scenario port, `network_mode`, or non-internal network. T8/T9 re-prove
   this from the live guest. An internal + isolated Docker bridge has no host-side gateway address and no route off the
   bridge, so a target cannot reach the VM's NIC, its routing table, or `cr-acc0`. This is the same mechanism the
   analysis mode relies on.
2. **The only multi-homed container is `cr-jump`, and it does not route.** It holds no NET_ADMIN/NET_RAW/SYS_ADMIN, has
   `no-new-privileges` and `ip_forward=0` in its netns, and runs no privileged process reachable by the student
   (sshd privsep, user `student`). So it cannot become a router between the lab networks and `cr-acc0`. Even if it
   *forwarded* (e.g. a userspace relay started by the student), traffic leaving through `cr-acc0` toward the access NIC
   hits layers 3–5.
3. **The VM does not route or originate on the access NIC** (guest nftables, enforced in the VM's netns, outside every
   container's control). Only DNAT'ed `tcp/2222→cr-acc0:22` is forwarded *in*. `oifname <access iface>` allows only
   `established,related`, so no new flow can originate from the VM or any container out of the access NIC. Input from
   the access NIC and from `cr-acc0` to the VM itself is dropped (VM services stay dark; the jump cannot reach the VM's
   own sshd or Docker host ports). There is also **no default route** (`ipconfig0` without `gw`, T6).
4. **The hypervisor filters the NIC, outside the guest** (PVE firewall, T4/T5): `policy_out=DROP` (replies only),
   `policy_in=DROP` with one exception (tcp/2222 from the bastion IP), plus `ipfilter`/`macfilter` against
   spoofing. A full guest root compromise (container escape → VM root, which could flush layer 3) still cannot send
   new traffic onto the bridge or reach another student's VM, because this layer is enforced on the PVE host.
5. **The access bridge itself leads nowhere.** It has no uplink port and no host address (preflight, re-read before
   every training deploy). The only other attached machine is the bastion, whose sshd does not listen on the access
   side. The ops runbook also adds bastion guest filtering, PVE firewall rules on both bastion NICs, and `ip_forward=0`.
6. **Students can reach only their own jump box.** Bastion keys are `restrict` (no shell, no TTY, no agent/X11, no
   remote forward) + `port-forwarding` + `permitopen="<own lease IP>:2222"` + `expiry-time`. The jump's sshd has all
   forwarding off. Cross-student traffic is blocked at layers 3 and 4 on both ends. Teardown removes the key from the
   bastion **before** shutdown. A lease IP stays reserved (`revoke_pending`) until the bastion confirms the new file
   and no reservation can hold that IP. This stops a re-issued IP from being reachable with an old key.

So the only new flows the training mode creates are: `student → bastion:22` (LAN, owner firewall), `bastion →
<lease IP>:2222` (one TCP channel per key), and `→ cr-jump:22`. Everything a target can reach is identical to analysis mode.

### Residual risks / review points (honest list)
- **sshd exposure.** Bastion sshd is a LAN-facing service. A pre-auth sshd bug gives a foothold on a VM with a leg on the
  access bridge. Layer 4 (hypervisor firewall on the bastion's access NIC: OUT tcp/2222 to the subnet only) is what
  bounds that; it is an ops item, not enforced by this code. Same class of risk for `cr-jump` sshd from a student's point
  of view (it would give container root, still inside layers 2–4).
- **Boot window (closed by F6).** On first deploy, layer 3 is absent until the platform writes the ruleset and restarts
  the unit, but no container exists yet and layer 4 is active. On any later boot, managed or not, the mandatory unit
  loads layer 3 before `docker.service`, and Docker requires it. The remaining window is the guest's early boot before
  Docker, when only the VM itself (whose own services sit behind layer 4's single 2222 rule) is up.
- **Established sessions outlive revocation/expiry.** `expiry-time` and removing the key block *new* logins only. An open
  session ends when the worker is destroyed (teardown always destroys). Session TTL enforcement belongs to the
  provisioning workstream (auto-teardown).
- **Student can attack targets → is the point.** A compromised target can reach `cr-jump` (same lab network) and then
  try a container escape. This is the same exposure the analysis attacker container already has. `cr-jump` is
  hardened more than `oss-attacker` is today.
- **Cloud-init applying `ipconfig0` on the linked clone** and the template having `/usr/sbin/nft` + `/usr/sbin/ip` are
  assumptions until the first live run, as are the presence of the mandatory unit and real `systemctl show` output. All fail **closed** (T6/T7 or unit restart error → owned cleanup).
- **One bastion, one file per instance.** Each instance rewrites only its own file under its placement lock (source of
  truth = its lease table), avoiding a partial QGA write by staging + `mv -f`, and confirming it by checksum. The farm-global
  registry must really be shared (ops §6). Live farm evidence catches a misconfigured registry for addresses in use, but
  not two instances allocating the same free address at the same instant.

## Verification (2026-12-04)
- **Round 2 (after review):** `pytest app ../../tests/unit`: **704 passed, 2 failed** (the same 2 pre-existing fixture
  failures). That is 602 pre-existing + 86 in `test_training_access.py` + **16/16 reviewer proof tests**. Real-tool
  checks: the exact nft readback accepts the real `nft -j` listing and rejects it for a different IP; on a real
  `docker compose create` of a training lab (Docker 29.5.2), `compose_errors` and `jump_hostconfig_errors` both return `[]`
  (real `CapAdd` is `CAP_`-prefixed, keys bind in `Binds`); `systemd-analyze verify` passes for the unit; the
  OpenSSH self-test is **12/12**, including two instances sharing the bastion (instance B's student authenticates
  via the union file but `permitopen` refuses instance A's lab).
- Round 1: `pytest app ../../tests/unit` (from `apps/api`): **680 passed, 2 failed**. The 2 failures are pre-existing and
  identical on the base commit: `test_local_compose_integration.py` (2 tests) get HTTP 422
  `inventory_plan_mismatch` from fixture data; this is not deploy code. Before the change: 602 passed / same 2 failed.
  `test_training_access.py`: 78 passed. It covers the training branch (one access NIC ok; **second NIC fails**; wrong
  bridge / no firewall / extra NIC option / e1000 fail; gateway or wrong IP fail; **target network not internal or not
  isolated fails**; target on access net / publishing ports fails; jump ports or NET_ADMIN fail; default route, extra
  address, missing nft, MAC mismatch fail; each firewall deviation and unreadable datacenter firewall fail; **nonce
  mismatch fails**; missing lease / lease-description IP disagreement / training disabled / unknown mode fail; an
  analysis worker with a NIC still gets the exact old analysis result and never calls the training code). It also
  covers the client guard, settings validation, pool/leases, keys + renderers, compose, nft text, access-bridge check,
  training deploy order (NIC/firewall before boot → keys → nft → compose up → isolation → bastion), failure teardown
  frees a never-published lease, missing host setup refuses before clone, disabled refuses, analysis `up` never touches
  the access layer, down revokes at the bastion before destroy, an unreachable bastion keeps the IP reserved, bastion
  sync drops orphans, and the manager never records the private key.
- **nftables:** the rendered ruleset passed `nft -c`, applied twice (idempotent), and the real `nft -j list` output
  passed `nft_errors` (Alpine 3.22 container's own netns; host rules untouched).
- **Compose:** the rendered training Compose passes `docker compose config` (Docker 29.5.2).
- **OpenSSH policy end to end** (`infra/templates/access/selftest.sh`, real images and configs, real renderer output;
  socat stands in for the worker DNAT): **11/11 pass**: student reaches own jump (`whoami=student`, `CapEff=0`); no
  shell or TTY on the bastion; bastion forwarding to any other destination and to the jump's :22 directly refused
  (`stdio forwarding failed`); `-R` refused; forwarding from the jump refused; unknown key, root, **expired** and
  **revoked** keys refused (`Permission denied (publickey)`). Transcript of that run:
  `/tmp/claude-1000/s/675372955484/scratchpad/selftest-run1/transcript.txt` (scratch).
- **Not done: live PVE test.** The prerequisites do not exist (see TL;DR). The first live run, after the ops runbook, is
  written in `ws-access-ops.md` §8 and must use its own reservation DB/data dir in 900100–900999.

## Decisions for the Lead / owner
1. **Bridge:** the code refuses `vmbr990` as the access bridge (and `vmbr0`). `vmbr990` *physically* meets the L2
   requirements (no port, no IP), and the token already has `SDN.Use` on it. But reusing it would break the simple
   analysis invariant "no VM NIC is ever on vmbr990", which V1 and the analysis docs rely on. Recommended: a dedicated
   `vmbr991`. The name `vmbr-access` from the brief is used here as the *role*, because PVE Linux bridges must be
   named `vmbrN`. If the owner prefers `vmbr990` to avoid host work, that is a one-line change in
   `AccessSettings.validate` plus a review sign-off.
2. **Sys.Audit on `/`** (read-only, non-propagating custom role) is required so training preflight can *prove* that the
   datacenter firewall is on. Without it, training stays refused. This is deliberate.
3. **Enabling the datacenter firewall** is a cluster-wide change (farm design D13). Runbook §3 gives a sequence that
   leaves the host and existing VMs unaffected, but it is the owner's call.
4. **Student forwarding on the jump** is off (`restrict,pty`). Allowing `-L` pivots to the student's laptop would be a
   product decision.
