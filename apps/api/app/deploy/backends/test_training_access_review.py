"""Security-review proofs for the training access layer (commit f7a11b8).

Each test asserts the behaviour the design claims; a failure is a review finding.
Fixtures are reused from test_training_access.py (no PVE, QGA, Docker or network calls).
"""
from __future__ import annotations

import json

import pytest

from app.deploy.backends import pve_access
from app.deploy.backends.proxmox import _placement_lock
from app.deploy.backends.test_training_access import (
    HOST, IFACE, IP, PUBKEY, SCENARIO, VMID, Guest, deploy_backend, guest_compose_config, leases_in,
    nft_listing, report, source_compose, training_backend)


def _seed_lease(tmp_path, *, state: str, scenario: str = "old-scn") -> None:
    with _placement_lock(str(tmp_path / "r.db")) as db:
        pve_access.ensure_schema(db)
        db.execute("INSERT INTO pve_access_leases VALUES(?,?,?,?,?,?,?,?,?)",
                   (VMID, IP, scenario, HOST, PUBKEY, "SHA256:old", "2099-01-01T00:00:00+00:00", state, "now"))
        db.commit()


# F1 — key lifecycle: a failed allocate on a reused VMID deletes ANOTHER worker's lease that the bastion
# never confirmed removing, so its IP becomes re-leasable while the bastion may still route the old key.
@pytest.mark.parametrize("state", ["revoke_pending",   # down() ran while the bastion was unreachable
                                   "active"])          # worker reaped by reap_orphans (no bastion sync)
def test_vmid_collision_never_frees_another_workers_unconfirmed_lease(tmp_path, state):
    backend, _, _ = deploy_backend(tmp_path)       # _next_vmid -> VMID, whose old VM is gone
    _seed_lease(tmp_path, state=state)
    result = backend.up(SCENARIO, source_compose(), host_id=HOST, deploy_mode="training")
    assert not result["ok"]
    backend._sync_bastion.assert_not_called()     # bastion was never told to forget the old key ...
    remaining = [(lease["vmid"], lease["ip"], lease["fingerprint"]) for lease in leases_in(tmp_path)]
    assert remaining == [(VMID, IP, "SHA256:old")], "old lease (and its IP hold) must survive"


def test_freed_address_is_reissued_while_old_key_was_never_revoked(tmp_path):
    """Consequence of F1: the next training deploy is handed the same access IP as the old key's permitopen."""
    backend, _, _ = deploy_backend(tmp_path)
    _seed_lease(tmp_path, state="revoke_pending")
    backend.up(SCENARIO, source_compose(), host_id=HOST, deploy_mode="training")   # fails, clobbers lease
    backend._next_vmid.return_value = VMID + 1
    second = backend.up(SCENARIO, source_compose(), host_id=HOST, deploy_mode="training")
    assert not (second.get("ok") and second["access"]["access_ip"] == IP), \
        "an IP whose old bastion key was never confirmed revoked was re-issued to a new lab"


# F2 — runtime readback (T8) of the only multi-homed container misses capability spellings Docker accepts.
@pytest.mark.parametrize("caps", [["ALL"], ["CAP_NET_ADMIN"], ["net_admin"], ["CAP_SYS_ADMIN"], ["NET_RAW".lower()]])
def test_jump_readback_rejects_any_spelling_of_network_privilege(caps):
    assert pve_access.compose_errors(guest_compose_config(jump_caps=caps), SCENARIO, IP)


def test_isolation_report_fails_for_a_jump_with_cap_add_all(tmp_path):
    backend = training_backend(tmp_path, guest=Guest(compose=guest_compose_config(jump_caps=["ALL"])))
    assert report(backend)["isolated"] is False


def test_jump_readback_requires_no_new_privileges_and_ip_forward_off():
    document = guest_compose_config()
    document["services"]["cr-jump"]["sysctls"] = {"net.ipv4.ip_forward": "1"}   # and no security_opt at all
    assert pve_access.compose_errors(document, SCENARIO, IP)


# F3 — guest nftables readback only counts drops; an inserted accept before them passes.
def test_nft_readback_rejects_an_accept_rule_ahead_of_the_access_nic_drops():
    rows = json.loads(nft_listing())["nftables"]
    rows.insert(1, {"rule": {"chain": "output", "expr": [
        {"match": {"left": {"meta": {"key": "oifname"}}, "right": IFACE}}, {"accept": None}]}})
    rows.insert(1, {"rule": {"chain": "forward", "expr": [
        {"match": {"left": {"meta": {"key": "oifname"}}, "right": IFACE}}, {"accept": None}]}})
    assert pve_access.nft_errors(json.dumps({"nftables": rows}), IFACE)


# F4 — target privilege surface is not re-proved in training mode (a VM-root path collapses layers 1-3).
@pytest.mark.parametrize("extra", [{"volumes": ["/var/run/docker.sock:/var/run/docker.sock"]},
                                   {"pid": "host"}, {"cap_add": ["SYS_ADMIN"]},
                                   {"devices": ["/dev/mem:/dev/mem"]}])
def test_training_readback_rejects_a_target_that_can_reach_vm_root(extra):
    document = guest_compose_config()
    document["services"]["web"].update(extra)
    assert pve_access.compose_errors(document, SCENARIO, IP)


# F5 — leases live in one reservation DB, but the bastion file and the access bridge are farm-global.
def test_two_api_instances_never_lease_the_same_access_ip(tmp_path):
    from app.deploy.backends.test_training_access import ACCESS
    keys = [pve_access.StudentKey("x", PUBKEY, "SHA256:a"), pve_access.StudentKey("x", PUBKEY, "SHA256:b")]
    ips = []
    for index, key in enumerate(keys):            # e.g. .pve-live and .pve-access-test (ops runbook §8)
        with _placement_lock(str(tmp_path / f"instance{index}.db")) as db:
            ips.append(pve_access.allocate_lease(db, ACCESS, vmid=900101 + index, scenario_id=SCENARIO,
                                                 host_id=HOST, key=key)["ip"])
    assert ips[0] != ips[1], "two labs on the same access bridge got the same address"
