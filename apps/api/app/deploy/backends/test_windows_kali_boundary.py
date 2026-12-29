"""The Windows entry points never touch another mode's VM (review H2). Mock-only: the kali-lab ``Farm`` fake
behind the real PveClient guard, with a live two-VM kali lab present."""
from __future__ import annotations

import json

import pytest

from app.deploy.backends import pve_access
from app.deploy.backends import test_kali_lab as kali
from app.deploy.backends.proxmox import ProxmoxBackend, _placement_lock, _reservations
from app.deploy.backends.pve_access import WindowsTargetSettings
from app.deploy.pve_client import PveSettings

WIN = WindowsTargetSettings(enabled=True)
TEMPLATE = pve_access.WIN_TEMPLATE_VMID
WIN_HOST = "win-host"


class MixedFarm(kali.Farm):
    """The kali-lab farm plus the protected Windows template; a clone inherits the template's vmbr0 net0."""

    def __init__(self, settings):
        super().__init__(settings)
        self.vms[TEMPLATE] = {"config": {
            "name": "WindowsServer2019", "template": 1, "memory": 4096, "cores": 4, "ostype": "win10",
            "net0": "e1000=BC:24:11:80:00:00,bridge=vmbr0", "tags": "windows", "description": "win template"},
            "status": "stopped"}

    def answer(self, method, path, params, data, record):
        if path == "/api2/json/pools/cr-range":              # the Windows template is not a cr-range member
            return {"members": [{"vmid": v} for v in self.vms if v != TEMPLATE]}
        if method == "PUT" and path.endswith("/config") and str(data.get("net0", "")).startswith("e1000,"):
            data["net0"] = data["net0"].replace("e1000", "e1000=BC:24:11:00:01:01", 1)
        return super().answer(method, path, params, data, record)


@pytest.fixture
def mixed(tmp_path):
    settings = PveSettings(base_url="https://192.0.2.1:8006", fingerprint="0" * 64, token_id="t", token_secret="s",
                           mode="live", reservation_db=str(tmp_path / "r.db"), task_poll_interval=0.0,
                           pool_memory_mib=65536)
    farm = MixedFarm(settings)
    backend = ProxmoxBackend(settings, client=farm, kali=kali.KALI, windows=WIN)
    lab = kali.up(backend)
    assert lab["ok"], lab
    return backend, farm, lab


def writes_since(farm, start):
    return [r for r in farm.records[start:] if r["method"] != "GET"]


def lab_intact(backend, farm, lab):
    reservations, labs = kali.durable(backend)
    assert {lab["vmid"], lab["target_vmid"]} <= set(farm.vms)
    assert all(farm.vms[v]["status"] == "running" for v in (lab["vmid"], lab["target_vmid"]))
    assert {r["host_id"] for r in reservations} >= {kali.KALI_HOST, kali.TARGET_HOST}
    assert len(labs) == 1 and labs[0]["state"] == "active"


@pytest.mark.parametrize("host", [kali.KALI_HOST, kali.TARGET_HOST])
def test_windows_down_refuses_a_live_kali_lab_vm_and_touches_nothing(mixed, host):
    backend, farm, lab = mixed
    start = len(farm.records)
    result = backend.down_windows_target(kali.SCN, host_id=host)
    assert not result["ok"] and result["state"] == "refused"
    assert "not a windows-target VM" in result["error"]
    assert writes_since(farm, start) == []
    lab_intact(backend, farm, lab)


def test_windows_down_for_the_lab_host_id_or_an_unknown_host_leaves_the_kali_lab_alone(mixed):
    backend, farm, lab = mixed
    start = len(farm.records)
    for host in (kali.LAB, "nobody"):
        backend.down_windows_target(kali.SCN, host_id=host)
    assert writes_since(farm, start) == []
    lab_intact(backend, farm, lab)


@pytest.mark.parametrize("role", ["vmid", "target_vmid"])
def test_windows_orphan_cleanup_never_reaps_an_unreserved_kali_lab_vm(mixed, role):
    backend, farm, lab = mixed
    vmid = lab[role]
    host = kali.KALI_HOST if role == "vmid" else kali.TARGET_HOST
    with _placement_lock(backend.settings.reservation_db) as db:        # the reservation row is lost
        db.execute("DELETE FROM pve_worker_reservations WHERE vmid=?", (vmid,))
        db.commit()
        db.execute("BEGIN EXCLUSIVE")
    start = len(farm.records)
    result = backend.down_windows_target(kali.SCN, host_id=host)
    assert not result["ok"] and result["state"] == "refused"
    assert writes_since(farm, start) == []
    assert vmid in farm.vms and farm.vms[vmid]["status"] == "running"


def test_windows_down_refuses_a_partial_kali_reservation(mixed):
    backend, farm, lab = mixed
    with _placement_lock(backend.settings.reservation_db) as db:        # an interrupted kali lifecycle
        db.execute("UPDATE pve_worker_reservations SET state='clone_complete' WHERE vmid=?", (lab["vmid"],))
        db.commit()
        db.execute("BEGIN EXCLUSIVE")
    start = len(farm.records)
    result = backend.down_windows_target(kali.SCN, host_id=kali.KALI_HOST)
    assert not result["ok"] and result["state"] == "refused" and writes_since(farm, start) == []
    assert lab["vmid"] in farm.vms


def test_windows_health_never_runs_a_command_in_a_kali_vm(mixed):
    backend, farm, lab = mixed
    before = len(farm.execs)
    health = backend.windows_health(kali.SCN, vmid=lab["vmid"], host_id=kali.KALI_HOST)
    assert not health["qga_reachable"] and "not a windows-target VM" in health["error"]
    assert len(farm.execs) == before


def test_windows_vm_and_kali_lab_coexist_and_each_teardown_removes_only_its_own(mixed):
    backend, farm, lab = mixed
    up = backend.up_windows_target(kali.SCN, host_id=WIN_HOST)
    assert up["ok"], up
    win_vmid = up["vmid"]
    assert win_vmid not in (lab["vmid"], lab["target_vmid"])
    description = json.loads(farm.vms[win_vmid]["config"]["description"])
    assert pve_access.windows_identity_errors(description) == []
    assert "vmbr991" in farm.vms[win_vmid]["config"]["net0"] and "e1000" in farm.vms[win_vmid]["config"]["net0"]
    down = backend.down_windows_target(kali.SCN, host_id=WIN_HOST)
    assert down["ok"] and down["state"] == "removed" and win_vmid not in farm.vms
    lab_intact(backend, farm, lab)
    with _placement_lock(backend.settings.reservation_db) as db:
        assert {r["host_id"] for r in _reservations(db)} == {kali.KALI_HOST, kali.TARGET_HOST}
    # and the kali lab's own teardown still works and leaves the Windows template alone
    assert backend.down_kali_lab(kali.SCN, host_id=kali.LAB)["ok"]
    assert kali.workers(farm) == [] and TEMPLATE in farm.vms
