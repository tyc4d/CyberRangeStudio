"""Teardown verification and orphan-reaper contract tests; no PVE, QGA, or network calls."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.deploy.backends import proxmox
from app.deploy.backends.proxmox import OWNER, ProxmoxBackend, ProxmoxBackendError, _placement_lock
from app.deploy.pve_client import PveClient, PveError, PveSettings

SCENARIO = "teardown-scenario"
HOST = "worker"
NONCE = "abcdef123456"


def owner_token(db_path) -> str:
    with _placement_lock(str(db_path)) as db:
        return proxmox._reservation_owner(db)


def worker_config(scenario_id=SCENARIO, host_id=HOST, nonce=NONCE, owner=None, tags=None):
    description = {"created_by": OWNER, "scenario_id": scenario_id, "host_id": host_id,
                   "role": "worker", "template": 900000, "backend_instance": "codex-20261115",
                   "creation_nonce": nonce}
    if owner is not None:
        description["reservation_owner"] = owner
    return {"name": f"cr-{scenario_id}-worker",
            "tags": tags or f"cyberrange;cr-scn-{scenario_id};cr-role-worker;cr-inst-codex-20261115",
            "description": json.dumps(description)}


class FarmClient:
    """Minimal read-only farm: pool membership plus per-VMID config and status."""

    def __init__(self, vms: dict[int, dict]):
        self.vms = vms
        self.status = {vmid: "running" for vmid in vms}

    def request(self, method, path, **kwargs):
        assert method == "GET", (method, path)
        if path == "/api2/json/pools/cr-range":
            return {"data": {"members": [{"vmid": 900000}, *({"vmid": v} for v in self.vms)]}}
        for vmid, config in self.vms.items():
            if path == f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/config":
                return {"data": dict(config)}
            if path == f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/current":
                return {"data": {"status": self.status[vmid]}}
        raise AssertionError(f"unexpected API request: {method} {path}")


def guard_client() -> PveClient:
    client = PveClient.__new__(PveClient)
    client.settings = SimpleNamespace(mode="live")
    return client


def backend_for(db_path, client) -> ProxmoxBackend:
    settings = PveSettings(base_url="https://192.0.2.1:8006", fingerprint="0" * 64,
                           token_id="unit-test", token_secret="unit-test", mode="live",
                           reservation_db=str(db_path), task_poll_interval=0.0)
    return ProxmoxBackend(settings, client=client)


def test_owner_token_is_stable_per_reservation_database(tmp_path):
    first = owner_token(tmp_path / "a.db")
    assert first == owner_token(tmp_path / "a.db")
    assert first != owner_token(tmp_path / "b.db")


def test_down_without_reservation_reaps_this_instances_running_worker(tmp_path):
    db_path = tmp_path / "r.db"
    client = FarmClient({900101: worker_config(owner=owner_token(db_path))})
    backend = backend_for(db_path, client)
    backend._shutdown_and_destroy_owned = Mock()

    result = backend.recover_down(SCENARIO, host_id=HOST)

    assert result["found"] and result["ok"] and result["state"] == "removed"
    assert result["recovered_orphan"] and result["vmid"] == 900101
    backend._shutdown_and_destroy_owned.assert_called_once_with(
        900101, SCENARIO, HOST, creation_nonce=NONCE)


@pytest.mark.parametrize("owner", [None, "f" * 32])
def test_down_without_reservation_never_reports_stopped_for_another_instances_worker(tmp_path, owner):
    db_path = tmp_path / "r.db"
    client = FarmClient({900102: worker_config(owner=owner)})
    backend = backend_for(db_path, client)
    backend._shutdown_and_destroy_owned = Mock()

    result = backend.recover_down(SCENARIO, host_id=HOST)

    assert result["found"] is True and result["ok"] is False and result["state"] == "uncertain"
    assert result["vmid"] == 900102
    backend._shutdown_and_destroy_owned.assert_not_called()


def test_down_without_reservation_is_uncertain_when_reap_cannot_be_verified(tmp_path):
    db_path = tmp_path / "r.db"
    client = FarmClient({900101: worker_config(owner=owner_token(db_path))})
    backend = backend_for(db_path, client)
    backend._shutdown_and_destroy_owned = Mock(side_effect=ProxmoxBackendError("not verified stopped"))

    result = backend.recover_down(SCENARIO, host_id=HOST)

    assert result["ok"] is False and result["state"] == "uncertain" and "not verified" in result["error"]


def test_down_without_reservation_is_uncertain_when_farm_is_unreadable(tmp_path):
    client = Mock()
    client.request.side_effect = PveError("PVE request failed")
    backend = backend_for(tmp_path / "r.db", client)

    result = backend.recover_down(SCENARIO, host_id=HOST)

    assert result["found"] is True and result["ok"] is False


def test_other_scenarios_and_unowned_vms_keep_not_found(tmp_path):
    db_path = tmp_path / "r.db"
    client = FarmClient({900101: worker_config(scenario_id="other-scenario", owner=owner_token(db_path)),
                         900102: {"name": "cr-pending-x", "tags": "", "description": ""}})
    backend = backend_for(db_path, client)
    backend._shutdown_and_destroy_owned = Mock()

    assert backend.recover_down(SCENARIO, host_id=HOST) == {"found": False, "ok": True, "state": "not_found"}
    backend._shutdown_and_destroy_owned.assert_not_called()


def test_reaper_dry_run_reports_and_apply_reaps_only_own_unreserved_workers(tmp_path):
    db_path = tmp_path / "r.db"
    token = owner_token(db_path)
    client = FarmClient({
        900101: worker_config(scenario_id="orphan-a", owner=token, nonce="111111111111"),
        900102: worker_config(scenario_id="demo-b", owner=None),                       # legacy / other instance
        900103: worker_config(scenario_id="reserved-c", owner=token, nonce="333333333333"),
        900104: worker_config(scenario_id="bad-tags", owner=token, tags="cyberrange"),  # incomplete proof
    })
    with _placement_lock(str(db_path)) as db:
        proxmox._persist_reservation(db, scenario_id="reserved-c", host_id=HOST, vmid=900103, state="active")
    backend = backend_for(db_path, client)
    backend._shutdown_and_destroy_owned = Mock()

    dry = backend.reap_orphans()
    assert [w["vmid"] for w in dry["orphans"]] == [900101]
    assert [w["vmid"] for w in dry["not_ours"]] == [900102]
    assert dry["reserved"] == [900103] and dry["unowned"] == [900104]
    backend._shutdown_and_destroy_owned.assert_not_called()

    applied = backend.reap_orphans(apply=True)
    assert applied["ok"] and applied["reaped"] == [900101]
    backend._shutdown_and_destroy_owned.assert_called_once_with(
        900101, "orphan-a", HOST, creation_nonce="111111111111")


def test_shutdown_is_bounded_with_force_stop_then_verified_before_delete(tmp_path):
    client = FarmClient({900101: worker_config()})
    backend = backend_for(tmp_path / "r.db", client)
    backend._assert_owned = Mock(return_value=worker_config())
    writes = []

    def owned_write(method, path, data, *args):
        writes.append((method, path, data))
        client.status[900101] = "stopped"

    backend._owned_write = owned_write
    backend._destroy_owned = Mock()

    backend._shutdown_and_destroy_owned(900101, SCENARIO, HOST, creation_nonce=NONCE)

    assert writes == [("POST", "/api2/json/nodes/pve4-bbf/qemu/900101/status/shutdown",
                       {"forceStop": 1, "timeout": proxmox._SHUTDOWN_FORCE_AFTER_SECONDS})]
    backend._destroy_owned.assert_called_once()


def test_worker_that_never_stops_is_not_deleted_and_errors_clearly(tmp_path, monkeypatch):
    client = FarmClient({900101: worker_config()})
    backend = backend_for(tmp_path / "r.db", client)
    backend._assert_owned = Mock(return_value=worker_config())
    backend._owned_write = Mock()
    backend._destroy_owned = Mock()
    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(proxmox.time, "monotonic", lambda: next(clock))

    with pytest.raises(ProxmoxBackendError, match="not verified stopped"):
        backend._shutdown_and_destroy_owned(900101, SCENARIO, HOST, creation_nonce=NONCE)
    backend._destroy_owned.assert_not_called()


def test_shutdown_nonce_mismatch_refuses_before_any_write(tmp_path):
    client = FarmClient({900101: worker_config(nonce="999999999999")})
    backend = backend_for(tmp_path / "r.db", client)
    backend._assert_owned = Mock(return_value=worker_config(nonce="999999999999"))
    backend._owned_write = Mock()

    with pytest.raises(ProxmoxBackendError, match="nonce"):
        backend._shutdown_and_destroy_owned(900101, SCENARIO, HOST, creation_nonce=NONCE)
    backend._owned_write.assert_not_called()


@pytest.mark.parametrize("data", [{"forceStop": 1, "timeout": 0}, {"forceStop": 1, "timeout": 301},
                                  {"forceStop": 0, "timeout": 60}, {"forceStop": 1, "timeout": "60"},
                                  {"forceStop": 1, "timeout": 60, "skiplock": 1}])
def test_client_guard_limits_shutdown_parameters(data):
    client = guard_client()
    client._owner_proof = 900101
    with pytest.raises(PveError):
        client._guard("POST", "/api2/json/nodes/pve4-bbf/qemu/900101/status/shutdown", {}, data)
    client._guard("POST", "/api2/json/nodes/pve4-bbf/qemu/900101/status/shutdown", {},
                  {"forceStop": 1, "timeout": 90})


@pytest.mark.parametrize("vmid", [501, 2001, 3004, 80000, 80001, 900000, 900099, 901000])
def test_client_guard_refuses_shutdown_outside_worker_range(vmid):
    client = guard_client()
    client._owner_proof = vmid
    with pytest.raises(PveError):
        client._guard("POST", f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/shutdown", {},
                      {"forceStop": 1, "timeout": 90})


@pytest.mark.parametrize("vmid", [501, 2001, 80000, 900000])
def test_scan_ignores_protected_and_template_vmids(tmp_path, vmid):
    db_path = tmp_path / "r.db"
    client = FarmClient({})
    client.request = Mock(side_effect=lambda method, path, **kw: (
        {"data": {"members": [{"vmid": vmid}]}} if path == "/api2/json/pools/cr-range"
        else (_ for _ in ()).throw(AssertionError(path))))
    backend = backend_for(db_path, client)
    report = backend.reap_orphans(apply=True)
    assert report == {"apply": True, "orphans": [], "not_ours": [], "reserved": [], "unowned": [],
                      "reaped": [], "errors": [], "ok": True}
