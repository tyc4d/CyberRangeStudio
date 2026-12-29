"""windows-target mode: one Windows Server VM, a linked clone of the protected template 80000, on vmbr991.

No PVE or network calls. ``WinFarm`` is a stateful PVE fake BEHIND the real PveClient request guard, so the
allowlist, the ownership proofs, the protected-VMID rules and every read-back run for real; only HTTP transport
is replaced. The Lead runs all live PVE verification; these tests are mock-only.
"""
from __future__ import annotations

import json
import re

import pytest

from app.deploy.backends import proxmox, pve_access
from app.deploy.backends.proxmox import ProxmoxBackend, ProxmoxBackendError, _placement_lock, _reservations
from app.deploy.backends.pve_access import AccessError, WindowsTargetSettings
from app.deploy.pve_client import PveClient, PveError, PveSettings, PROTECTED_VMIDS, _request_summary

SCN = "win-scn"
HOST = "win-host"
WIN = WindowsTargetSettings(enabled=True)
Q = "/api2/json/nodes/pve4-bbf/qemu"
GIB = 1024 ** 3
TEMPLATE = pve_access.WIN_TEMPLATE_VMID       # 80000
# The template's inherited tags + description; template_fingerprint() is computed over exactly these.
TEMPLATE_TAGS = "windows;eval"
TEMPLATE_DESC = "Windows Server 2019 evaluation template"


class WinFarm(PveClient):
    def __init__(self, settings):
        self.settings, self.records, self.vms, self.execs = settings, [], {}, []
        self.tasks, self.pids = {}, {}
        self.bridge = {"iface": "vmbr991", "type": "bridge", "bridge_ports": ""}
        # Guests on the node that are NOT cr-range members (e.g. a normal VM on vmbr0).
        self.external: dict[str, dict[int, dict]] = {"qemu": {501: {"net0": "virtio=A,bridge=vmbr0"}}, "lxc": {}}
        self.permissions = {"/vms": {"VM.Audit": 1}}
        self.fail_clone = False
        self.fail_delete: set[int] = set()
        # The approved Linux worker template (preflight requires it owned and in the pool).
        self.vms[900000] = {"config": {
            "name": "worker-template", "template": 1, "memory": 4096, "agent": "enabled=1", "bootdisk": "scsi0",
            "scsi0": "local-lvm:base-900000-disk-0,size=20G", "ide2": "local-lvm:vm-900000-cloudinit,media=cdrom",
            "tags": "cyberrange;cr-template;cr-role-template;cr-inst-codex-20261115",
            "description": json.dumps({"source_sha256": "a" * 64, "source_commit": "c", "host_id": "h"})},
            "status": "stopped"}
        # The protected Windows template. Never a cr-range member; cloned FROM, never written to.
        self.vms[TEMPLATE] = {"config": {
            "name": "WindowsServer2019", "template": 1, "memory": 4096, "cores": 4, "ostype": "win10",
            "scsi0": "local-lvm:base-80000-disk-0,size=32G", "net0": "e1000,bridge=vmbr0",
            "tags": TEMPLATE_TAGS, "description": TEMPLATE_DESC}, "status": "stopped"}

    # ---- transport (the real guard still runs)
    def request(self, method, path, *, params=None, data=None, purpose=""):
        params, data = dict(params or {}), dict(data or {})
        self._guard(method, path, params, data)
        record = _request_summary(method, path, params, data, purpose)
        self.records.append(record)
        return {"data": self.answer(method, path, params, data, record)}

    def task(self, kind, task_id):
        upid = f"UPID:pve4-bbf:{len(self.tasks) + 1:08X}:00000001:00000001:{kind}:{task_id}:cr@pve!t:"
        self.tasks[upid] = {"status": "stopped", "exitstatus": "OK"}
        return upid

    def _pool_members(self):
        # 80000 and external guests are not cr-range members.
        return [{"vmid": v} for v in self.vms if v != TEMPLATE]

    def answer(self, method, path, params, data, record):
        if path == "/api2/json/pools/cr-range":
            return {"members": self._pool_members()}
        if path == "/api2/json/version":
            return {"version": "9.2.2"}
        if path == "/api2/json/nodes/pve4-bbf/status":
            return {"memory": {"free": 64 * GIB}}
        if path.endswith("/storage/local-lvm/status"):
            return {"avail": 900 * GIB}
        if path == "/api2/json/nodes/pve4-bbf/network":
            return [{"iface": "vmbr990", "type": "bridge", "method": "manual", "method6": "manual",
                     "bridge_ports": ""}, dict(self.bridge)]
        if path == "/api2/json/access/permissions":
            return self.permissions
        listing = re.fullmatch(r"/api2/json/nodes/pve4-bbf/(qemu|lxc)", path)
        if listing:
            own = list(self.vms) if listing[1] == "qemu" else []
            return [{"vmid": v} for v in own + list(self.external[listing[1]])]
        outside = re.fullmatch(r"/api2/json/nodes/pve4-bbf/(qemu|lxc)/(\d+)/config", path)
        if outside and int(outside[2]) in self.external[outside[1]]:
            return dict(self.external[outside[1]][int(outside[2])])
        if path == "/api2/json/cluster/nextid":
            if params["vmid"] in self.vms:
                raise PveError("HTTP 400: VM already exists")
            return str(params["vmid"])
        if "/tasks/" in path:
            from urllib.parse import unquote
            return self.tasks[unquote(path.split("/tasks/")[1].rsplit("/", 1)[0])]
        vmid, _, suffix = path[len(Q) + 1:].partition("/")
        vmid = int(vmid)
        if suffix == "clone":
            if self.fail_clone:
                record["http_status"] = 500
                raise PveError("HTTP 500: refused")
            config = {k: v for k, v in self.vms[vmid]["config"].items() if k not in ("template", "net0")}
            self.vms[data["newid"]] = {"config": {**config, "name": data["name"]}, "status": "stopped"}
            return self.task("qmclone", vmid)
        vm = self.vms[vmid]
        if method == "DELETE":
            if vmid in self.fail_delete:
                raise PveError("HTTP 500: delete failed")
            del self.vms[vmid]
            return self.task("qmdestroy", vmid)
        if suffix == "config":
            if method == "PUT":
                if "net0" in data and "=" not in data["net0"].split(",")[0]:
                    model = data["net0"].split(",")[0]
                    data["net0"] = data["net0"].replace(model, f"{model}=BC:24:11:00:00:{vmid % 100:02X}", 1)
                vm["config"].update(data)
                return None
            return dict(vm["config"])
        if suffix == "status/current":
            return {"status": vm["status"]}
        if suffix in {"status/start", "status/shutdown"}:
            vm["status"] = "running" if suffix.endswith("start") else "stopped"
            return self.task("qmpower", vmid)
        if suffix == "agent/exec":
            self.execs.append((vmid, data["command"]))
            pid = len(self.pids) + 1
            self.pids[pid] = self.guest(vmid, vm, data["command"])
            return {"pid": pid}
        if suffix == "agent/exec-status":
            code, out = self.pids[int(params["pid"])]
            return {"exited": 1, "exitcode": code, "out-data": out}
        raise AssertionError((method, path))

    # ---- guest (Windows QGA): only read-only / no-op commands are ever issued
    def guest(self, vmid, vm, command):
        assert vm["status"] == "running"
        if command == ["cmd.exe", "/c", "exit", "0"]:
            return 0, ""
        if command == ["cmd.exe", "/c", "ver"]:
            return 0, "\r\nMicrosoft Windows [Version 10.0.17763.6414]\r\n"
        if command == ["cmd.exe", "/c", "hostname"]:
            return 0, "WIN-TARGET\r\n"
        raise AssertionError(("unexpected guest command", command))


@pytest.fixture
def win(tmp_path):
    settings = PveSettings(base_url="https://192.0.2.1:8006", fingerprint="0" * 64, token_id="t", token_secret="s",
                           mode="live", live_enabled=True, reservation_db=str(tmp_path / "r.db"),
                           reservation_db_explicit=True, task_poll_interval=0.0, pool_memory_mib=65536)
    farm = WinFarm(settings)
    return ProxmoxBackend(settings, client=farm, windows=WIN), farm


def durable(backend):
    with _placement_lock(backend.settings.reservation_db) as db:
        return _reservations(db)


def workers(farm):
    return sorted(v for v in farm.vms if 900100 <= v <= 900999)


def template_untouched(farm):
    """The protected Windows template was only ever cloned FROM: never written to or deleted."""
    assert TEMPLATE in farm.vms
    for r in farm.records:
        if r["method"] == "GET":
            continue
        m = re.fullmatch(rf"/api2/json/nodes/pve4-bbf/qemu/{TEMPLATE}(?:/(.*))?", r["path"])
        if m:
            assert m.group(1) == "clone", ("template was written", r)


# ----------------------------------------------------------------------------- deploy

def test_windows_vm_is_one_e1000_nic_on_the_isolated_bridge(win):
    backend, farm = win
    result = backend.up_windows_target(SCN, host_id=HOST)
    assert result["ok"], result
    vmid = result["vmid"]
    assert workers(farm) == [vmid] and 900100 <= vmid <= 900999 and vmid not in PROTECTED_VMIDS
    config = farm.vms[vmid]["config"]
    assert [k for k in config if re.fullmatch(r"net\d+", k)] == ["net0"]
    assert re.fullmatch(r"e1000=[0-9A-F:]{17},bridge=vmbr991,firewall=1", config["net0"])
    assert str(config["agent"]) == "1"                       # the guest agent is enabled before boot
    assert config["cores"] == 4 and config["memory"] == 4096
    description = json.loads(config["description"])
    assert description["deploy_mode"] == pve_access.WIN_TARGET_MODE
    assert description["lab_role"] == pve_access.WIN_ROLE and description["template"] == TEMPLATE
    assert description["role"] == "worker" and description["created_by"] == "cyberrange"
    # cloned FROM 80000 into the worker range; template never modified.
    clones = [r for r in farm.records if r["path"].endswith("/clone")]
    assert [r["path"].split("/")[-2] for r in clones] == [str(TEMPLATE)]
    assert clones[0]["metadata"]["newid"] == vmid and str(clones[0]["metadata"]["full"]) == "0"
    template_untouched(farm)
    reservations = durable(backend)
    assert {(r["vmid"], r["host_id"], r["state"]) for r in reservations} == {(vmid, HOST, "active")}
    assert result["isolation"]["isolated"] and result["isolation"]["checked"]


def test_isolation_guard_rejects_vmbr0_and_a_second_nic(win):
    backend, farm = win
    result = backend.up_windows_target(SCN, host_id=HOST)
    vmid = result["vmid"]
    good = farm.vms[vmid]["config"]["net0"]
    for bad in ("e1000=BC:24:11:00:00:01,bridge=vmbr0,firewall=1",
                "virtio=BC:24:11:00:00:01,bridge=vmbr991,firewall=1",     # wrong model
                "e1000=BC:24:11:00:00:01,bridge=vmbr991",                 # no firewall
                "e1000=BC:24:11:00:00:01,bridge=vmbr990,firewall=1"):     # analysis bridge
        farm.vms[vmid]["config"]["net0"] = bad
        report = backend.isolation_report(SCN, vmid=vmid, host_id=HOST)
        assert report["checked"] and not report["isolated"], bad
    farm.vms[vmid]["config"]["net0"] = good
    farm.vms[vmid]["config"]["net1"] = "e1000=BC:24:11:00:00:02,bridge=vmbr0"
    report = backend.isolation_report(SCN, vmid=vmid, host_id=HOST)
    assert report["checked"] and not report["isolated"]                   # a second NIC is refused


def test_multi_homed_guest_on_the_lab_bridge_blocks_deploy(win):
    backend, farm = win
    farm.vms[900500] = {"status": "stopped", "config": {
        "memory": 0, "net0": "virtio=A,bridge=vmbr0", "net1": "virtio=B,bridge=vmbr991"}}
    result = backend.up_windows_target(SCN, host_id=HOST)
    assert not result["ok"] and "900500" in result["error"] and workers(farm) == [900500]


@pytest.mark.parametrize("change", [
    {"enabled": False}, {"bridge": "vmbr0"}, {"bridge": "vmbr990"}, {"template_vmid": 900000},
    {"template_vmid": 80001}, {"cpu": 2}, {"memory_mib": 8192}, {"training_enabled": True}])
def test_settings_fail_closed(win, change):
    backend, farm = win
    backend._windows = WindowsTargetSettings(**{"enabled": True, **change})
    with pytest.raises(ProxmoxBackendError):
        backend.up_windows_target(SCN, host_id=HOST)
    assert workers(farm) == [] and durable(backend) == []


def test_settings_from_env(monkeypatch):
    for name in ("CR_PVE_WINDOWS_ENABLED", "CR_PVE_WINDOWS_TEMPLATE_VMID", "CR_PVE_ACCESS_BRIDGE",
                 "CR_PVE_TRAINING_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    assert WindowsTargetSettings.from_env() == WindowsTargetSettings(enabled=False)
    monkeypatch.setenv("CR_PVE_WINDOWS_ENABLED", "true")
    WindowsTargetSettings.from_env().validate()
    monkeypatch.setenv("CR_PVE_ACCESS_BRIDGE", "vmbr0")
    with pytest.raises(AccessError, match="vmbr991"):
        WindowsTargetSettings.from_env().validate()


def test_pool_memory_gate_blocks_before_any_clone(win):
    backend, farm = win
    backend.settings.pool_memory_mib = 4096 + 2048          # less than one 4096 MiB VM after the reserve
    # 900000 template allocates 4096 in the pool memory tally, leaving < 4096 free.
    result = backend.up_windows_target(SCN, host_id=HOST)
    assert result["state"] == "preflight_failed"
    assert workers(farm) == [] and durable(backend) == []
    template_untouched(farm)


# ----------------------------------------------------------------------------- the protected template

def test_template_80000_cannot_be_cloned_without_windows_mode(win):
    backend, farm = win
    farm.windows = None                                     # detach windows settings from the guard
    with pytest.raises(PveError, match="windows-target mode"):
        farm.request("POST", f"{Q}/{TEMPLATE}/clone",
                     data={"newid": 900100, "name": "cr-pending-x-abcdef012345", "pool": "cr-range", "full": 0})


def test_template_80000_and_other_protected_vmids_can_never_be_written(win):
    backend, farm = win
    for vmid in (TEMPLATE, 80001, 501, 2001):
        with pytest.raises(PveError):
            farm.request("PUT", f"{Q}/{vmid}/config", data={"cores": 8})
        with pytest.raises(PveError):
            farm.request("DELETE", f"{Q}/{vmid}")
    assert TEMPLATE in farm.vms and 80001 not in farm.vms   # nothing was deleted


def test_clone_target_must_be_in_worker_range_and_linked(win):
    backend, farm = win
    farm.windows = WIN
    for data in ({"newid": 80001, "name": "cr-pending-x-abcdef012345", "pool": "cr-range", "full": 0},
                 {"newid": 900100, "name": "cr-pending-x-abcdef012345", "pool": "cr-range", "full": 1},
                 {"newid": 900100, "name": "cr-pending-x-abcdef012345", "pool": "other", "full": 0},
                 {"newid": 900100, "name": "not-a-pending-name", "pool": "cr-range", "full": 0}):
        with pytest.raises(PveError):
            farm.request("POST", f"{Q}/{TEMPLATE}/clone", data=data)


# ----------------------------------------------------------------------------- teardown

def test_teardown_proves_removal_and_is_idempotent(win):
    backend, farm = win
    vmid = backend.up_windows_target(SCN, host_id=HOST)["vmid"]
    assert vmid in farm.vms
    result = backend.down_windows_target(SCN, host_id=HOST)
    assert result["ok"] and result["state"] == "removed", result
    assert vmid not in farm.vms and workers(farm) == [] and durable(backend) == []
    # idempotent: a second teardown confirms nothing is left.
    again = backend.down_windows_target(SCN, host_id=HOST)
    assert again["ok"] and again["state"] == "removed"
    template_untouched(farm)


def test_failed_isolation_tears_the_vm_back_down(win):
    backend, farm = win
    # Make the post-boot isolation check fail by refusing the access bridge proof mid-deploy is hard to time;
    # instead, prove failure-path cleanup by making delete fail is covered elsewhere. Here: a deploy whose
    # farm scan passes but whose VM, once up, is multi-homed, must not be left behind.
    # Simulate by injecting a second NIC through a monkeypatched create that adds net1 after the NIC write.
    original = backend._create_windows_vm

    def tampered(reservation_db, windows, *, scenario_id, host_id, vmid, source):
        original(reservation_db, windows, scenario_id=scenario_id, host_id=host_id, vmid=vmid, source=source)
        farm.vms[vmid]["config"]["net1"] = "e1000=BC:24:11:00:00:99,bridge=vmbr0"

    backend._create_windows_vm = tampered
    result = backend.up_windows_target(SCN, host_id=HOST)
    assert not result["ok"] and result["state"] == "failed"
    assert result["cleanup"]["ok"] and workers(farm) == [] and durable(backend) == []


# ----------------------------------------------------------------------------- health (validator adapter)

def test_health_is_read_only_and_honest(win):
    backend, farm = win
    vmid = backend.up_windows_target(SCN, host_id=HOST)["vmid"]
    health = backend.windows_health(SCN, vmid=vmid, host_id=HOST)
    assert health["qga_reachable"] is True
    ids = {c["id"]: c["status"] for c in health["checks"]}
    assert ids["vm-running"] == "PASS" and ids["qga-reachable"] == "PASS"
    assert ids["os-version"] == "PASS" and "17763" in health["evidence"]["os-version"]
    assert health["evidence"]["hostname"] == "WIN-TARGET"
    # Honesty: QGA readiness is not exploit/AD/Horizon success.
    assert "not exploit" in health["note"]
    # Only read-only / no-op Windows commands were ever executed in the guest.
    for target_vmid, command in farm.execs:
        assert command in (["cmd.exe", "/c", "exit", "0"], ["cmd.exe", "/c", "ver"], ["cmd.exe", "/c", "hostname"])


def test_health_requires_active_reservation(win):
    backend, farm = win
    # No deploy: no reservation.
    health = backend.windows_health(SCN, vmid=900100, host_id=HOST)
    assert not health.get("qga_reachable") and "active durable reservation" in health["error"]
