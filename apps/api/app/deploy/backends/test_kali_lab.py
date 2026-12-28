"""kali-lab mode: two VMs per lab on vmbr991.

No PVE or network calls. ``Farm`` is a stateful PVE fake BEHIND the real PveClient request guard, so the
allowlist, the ownership proofs and every read-back run for real; only HTTP transport is replaced.
"""
from __future__ import annotations

import ipaddress
import json
import re
from urllib.parse import unquote

import pytest
import yaml

from app.deploy.backends import proxmox, pve_access
from app.deploy.backends.proxmox import ProxmoxBackend, ProxmoxBackendError, _placement_lock, _reservations
from app.deploy.backends.pve_access import AccessError, KaliLabSettings
from app.deploy.pve_client import PveClient, PveError, PveSettings, _request_summary

SCN = "kali-scn"
LAB = "lab-s1"
KALI_HOST, TARGET_HOST = f"{LAB}-kali", f"{LAB}-target"
KALI = KaliLabSettings(enabled=True)
LAB_OPTS = {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}
PORTS = [{"service": "web", "port": 8080, "published": 8080, "protocol": "tcp"}]
Q = "/api2/json/nodes/pve4-bbf/qemu"
GIB = 1024 ** 3


def compose() -> str:
    return yaml.safe_dump({
        "name": f"cr-demo-{SCN}",
        "services": {
            "web": {"container_name": f"cr-demo-{SCN}-web", "image": f"cr-demo-{SCN}-web:local",
                    "build": {"context": "../../templates/demo-app", "dockerfile": "Dockerfile", "pull": False},
                    "networks": ["external", "internal"]},
            "db": {"image": "postgres:16", "networks": ["internal"]}},
        "networks": {n: {"name": f"cr-demo-{SCN}-{n}", "internal": True, "driver_opts": dict(LAB_OPTS)}
                     for n in ("external", "internal")}})


class Farm(PveClient):
    def __init__(self, settings):
        self.settings, self.records, self.vms, self.execs = settings, [], {}, []
        self.tasks, self.pids = {}, {}
        self.bridge = {"iface": "vmbr991", "type": "bridge", "bridge_ports": ""}
        self.default_route: set[int] = set()
        self.ipv6: set[int] = set()
        self.external: dict[str, dict[int, dict]] = {"qemu": {501: {"net0": "virtio=A,bridge=vmbr0"}}, "lxc": {}}
        self.permissions = {"/vms": {"VM.Audit": 1}}
        self.fail_clone_of: dict[int, int] = {}
        self.fail_delete: set[int] = set()
        self.fail_compose = False
        self.vms[900000] = {"config": {
            "name": "worker-template", "template": 1, "memory": 4096, "agent": "enabled=1", "bootdisk": "scsi0",
            "scsi0": "local-lvm:base-900000-disk-0,size=20G", "ide2": "local-lvm:vm-900000-cloudinit,media=cdrom",
            "tags": "cyberrange;cr-template;cr-role-template;cr-inst-codex-20261115",
            "description": json.dumps({"source_sha256": "a" * 64, "source_commit": "c", "host_id": "h"})},
            "status": "stopped"}
        self.vms[900001] = {"config": {
            "name": "cr-kali-template", "template": 1, "memory": 4096, "agent": "1", "boot": "order=scsi0",
            "scsi0": "local-lvm:base-900001-disk-0,size=30G",
            "tags": "cyberrange;cr-template;cr-role-kali;cr-inst-codex-20261115"}, "status": "stopped"}

    # ---- transport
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

    def answer(self, method, path, params, data, record):
        if path == "/api2/json/pools/cr-range":
            return {"members": [{"vmid": v} for v in self.vms]}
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
            assert method == "GET"
            return dict(self.external[outside[1]][int(outside[2])])
        if path == "/api2/json/cluster/nextid":
            if params["vmid"] in self.vms:
                raise PveError("HTTP 400: VM already exists")
            return str(params["vmid"])
        if "/tasks/" in path:
            return self.tasks[unquote(path.split("/tasks/")[1].rsplit("/", 1)[0])]
        vmid, _, suffix = path[len(Q) + 1:].partition("/")
        vmid = int(vmid)
        if suffix == "clone":
            if vmid in self.fail_clone_of:
                record["http_status"] = self.fail_clone_of[vmid]
                raise PveError(f"HTTP {self.fail_clone_of[vmid]}: refused")
            config = {k: v for k, v in self.vms[vmid]["config"].items() if k != "template"}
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
                if "net0" in data:
                    data["net0"] = data["net0"].replace("virtio", f"virtio=BC:24:11:00:00:{vmid % 100:02X}")
                vm["config"].update(data)
                return None
            return dict(vm["config"])
        if suffix == "status/current":
            return {"status": vm["status"]}
        if suffix in {"status/start", "status/shutdown"}:
            vm["status"] = "running" if suffix.endswith("start") else "stopped"
            return self.task("qmpower", vmid)
        if suffix == "snapshot":
            return self.task("qmsnapshot", vmid)
        if suffix == "agent/file-write":
            vm.setdefault("files", {})[data["file"]] = data["content"]
            return None
        if suffix == "agent/exec":
            self.execs.append((vmid, data["command"]))
            pid = len(self.pids) + 1
            self.pids[pid] = self.guest(vmid, vm, data["command"])
            return {"pid": pid}
        if suffix == "agent/exec-status":
            code, out = self.pids[int(params["pid"])]
            return {"exited": 1, "exitcode": code, "out-data": out if isinstance(out, str) else json.dumps(out)}
        raise AssertionError((method, path))

    # ---- guest
    def guest(self, vmid, vm, command):
        assert vm["status"] == "running"
        mac = pve_access.parse_net(vm["config"].get("net0", "")).get("macaddr", "").lower()
        files = vm.get("files", {})
        netplan = yaml.safe_load(files.get(pve_access.NETPLAN_GUEST, "{}"))
        if command[0] == "/usr/sbin/ip":
            if "route" in command:
                return 0, [{"dst": "default"}] if vmid in self.default_route else []
            address = netplan["network"]["ethernets"]["ens18"]["addresses"][0] if netplan else None
            info = [{"family": "inet", "local": address.split("/")[0], "prefixlen": int(address.split("/")[1])}] \
                if address else []
            if vmid in self.ipv6:
                info.append({"family": "inet6", "local": "fe80::1", "prefixlen": 64})
            return 0, [{"ifname": "lo", "address": "00:00:00:00:00:00"},
                       {"ifname": "ens18", "address": mac, "addr_info": info}]
        if command[:2] == ["/usr/bin/docker", "compose"]:
            if "/opt/cr-runtime/docker-compose.yml" not in files:
                return 1, "no such file"
            document = yaml.safe_load(files["/opt/cr-runtime/docker-compose.yml"])
            if "config" in command:
                for service in document["services"].values():
                    service["ports"] = [
                        {"host_ip": m[1], "published": m[2], "target": int(m[3]), "protocol": m[4]}
                        for m in (re.fullmatch(r"([\d.]+):(\d+):(\d+)/(\w+)", p) for p in service.get("ports", []))]
                return 0, document
            if "ps" in command:
                return 0, [{"Service": s, "State": "running", "Health": ""} for s in document["services"]]
            return (1, "boom") if "up" in command and self.fail_compose else (0, "")
        if command[:3] == ["/usr/bin/docker", "network", "inspect"]:
            document = yaml.safe_load(files["/opt/cr-runtime/docker-compose.yml"])
            network = next(n for n in document["networks"].values() if n["name"] == command[-1])
            return 0, {"Name": network["name"], "Driver": "bridge", "Internal": network["internal"],
                       "Options": network["driver_opts"]}
        return 0, "ran" if command[0] == "/bin/sh" else ""


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setattr(proxmox, "_LAB_NETWORK_CHECKS", 2)
    settings = PveSettings(base_url="https://192.0.2.1:8006", fingerprint="0" * 64, token_id="t", token_secret="s",
                           mode="live", reservation_db=str(tmp_path / "r.db"), task_poll_interval=0.0,
                           pool_memory_mib=65536)
    farm = Farm(settings)
    return ProxmoxBackend(settings, client=farm, kali=KALI), farm


def up(backend, host_id=LAB, **kwargs):
    return backend.up(SCN, compose(), host_id=host_id, deploy_mode="kali-lab",
                      **{"target_ports": PORTS, **kwargs})


def durable(backend):
    with _placement_lock(backend.settings.reservation_db) as db:
        return _reservations(db), pve_access.kali_labs(db)


def workers(farm):
    return sorted(v for v in farm.vms if v >= 900100)


# ----------------------------------------------------------------------------- deploy

def test_lab_is_two_vms_with_one_nic_each_on_the_isolated_bridge(lab):
    backend, farm = lab
    result = up(backend)
    assert result["ok"], result
    kali, target = result["vmid"], result["target_vmid"]
    assert workers(farm) == sorted([kali, target])
    assert (result["kali_ip"], result["target_ip"]) == ("10.66.0.1", "10.66.0.2")
    clones = [r for r in farm.records if r["path"].endswith("/clone")]
    assert {r["path"].split("/")[-2]: r["metadata"]["newid"] for r in clones} == {"900001": kali, "900000": target}
    for vmid, ip in ((kali, "10.66.0.1"), (target, "10.66.0.2")):
        config = farm.vms[vmid]["config"]
        assert [k for k in config if re.fullmatch(r"net\d+", k)] == ["net0"]
        assert re.fullmatch(r"virtio=[0-9A-F:]{17},bridge=vmbr991,firewall=1", config["net0"])
        netplan = yaml.safe_load(farm.vms[vmid]["files"][pve_access.NETPLAN_GUEST])["network"]
        assert netplan["ethernets"]["ens18"]["addresses"] == [f"{ip}/30"]       # detected name, not eth0
        assert not re.search("gateway|routes|via", json.dumps(netplan))
    reservations, [record] = durable(backend)
    assert {(r["vmid"], r["host_id"], r["state"]) for r in reservations} == {
        (kali, KALI_HOST, "active"), (target, TARGET_HOST, "active")}
    assert (record["kali_vmid"], record["target_vmid"], record["subnet"]) == (kali, target, "10.66.0.0/30")
    assert not any("firewall" in r["path"] for r in farm.records)               # no per-lab firewall rules


def test_only_the_chosen_port_is_published_and_only_on_the_target_address(lab):
    backend, farm = lab
    result = up(backend)
    document = yaml.safe_load(farm.vms[result["target_vmid"]]["files"]["/opt/cr-runtime/docker-compose.yml"])
    assert document["services"]["web"]["ports"] == ["10.66.0.2:8080:8080/tcp"]
    assert "ports" not in document["services"]["db"] and document["services"]["db"]["networks"] == ["internal"]
    assert document["networks"]["cr-pub-web"]["driver_opts"] == {pve_access.MASQ_OPT: "false"}
    assert all(document["networks"][n]["internal"] is True for n in ("external", "internal"))
    assert "/opt/cr-runtime/docker-compose.yml" not in farm.vms[result["vmid"]]["files"]     # Kali runs none


def test_analysis_mode_stays_zero_nic_and_the_default(lab):
    backend, farm = lab
    with pytest.raises(ProxmoxBackendError, match="target_ports"):
        backend.up(SCN, compose(), target_ports=PORTS)
    result = backend.up(SCN, compose())
    assert result["ok"], result
    config = farm.vms[result["vmid"]]["config"]
    assert not any(re.fullmatch(r"net\d+", key) for key in config)
    assert "deploy_mode" not in json.loads(config["description"])
    assert getattr(farm, "kali", None) is None and durable(backend)[1] == []
    config["net0"] = "virtio=BC:24:11:00:00:01,bridge=vmbr991,firewall=1"
    report = backend.isolation_report(SCN, vmid=result["vmid"], host_id="worker")
    assert report["checked"] and not report["isolated"]                         # the bridge does not excuse a NIC


@pytest.mark.parametrize("change", [
    {"enabled": False}, {"bridge": "vmbr0"}, {"bridge": "vmbr990"}, {"bridge": "vmbr992"}, {"template_vmid": 900000},
    {"subnet_base": "192.168.16.0/20"}, {"subnet_base": "10.66.0.0/31"}, {"subnet_base": "10.66.0.1/16"},
    {"training_enabled": True}])
def test_settings_fail_closed(lab, change):
    backend, farm = lab
    backend._kali = KaliLabSettings(**{"enabled": True, **change})
    with pytest.raises(ProxmoxBackendError):
        up(backend)
    assert workers(farm) == [] and durable(backend) == ([], [])


def test_settings_from_env(monkeypatch):
    for name in ("CR_PVE_KALI_ENABLED", "CR_PVE_KALI_TEMPLATE_VMID", "CR_PVE_ACCESS_BRIDGE",
                 "CR_PVE_KALI_SUBNET_BASE", "CR_PVE_TRAINING_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    assert KaliLabSettings.from_env() == KaliLabSettings(enabled=False)
    monkeypatch.setenv("CR_PVE_KALI_ENABLED", "true")
    KaliLabSettings.from_env().validate()
    monkeypatch.setenv("CR_PVE_ACCESS_BRIDGE", "vmbr0")
    with pytest.raises(AccessError, match="vmbr991"):
        KaliLabSettings.from_env().validate()


def test_preflight_refusals_create_nothing(lab):
    backend, farm = lab
    cases = [(farm.bridge, "bridge_ports", "nic1"), (farm.bridge, "cidr", "10.66.0.254/24"),
             (farm.vms[900001]["config"], "tags", "cyberrange"),
             (farm.vms[900001]["config"], "net0", "virtio=BC:24:11:00:00:01,bridge=vmbr991")]
    for holder, key, value in cases:
        original = holder.get(key)
        holder[key] = value
        assert up(backend)["state"] == "preflight_failed", key
        holder.pop(key) if original is None else holder.update({key: original})
    backend.settings.pool_memory_mib = 8192 + 4096          # room for one VM, not two
    assert up(backend)["state"] == "preflight_failed"
    assert workers(farm) == [] and durable(backend) == ([], [])


def test_a_multi_homed_vm_on_the_lab_bridge_blocks_labs(lab):
    backend, farm = lab
    farm.vms[900002] = {"status": "stopped", "config": {"memory": 0, "net0": "virtio=A,bridge=vmbr0",
                                                       "net1": "virtio=B,bridge=vmbr991"}}
    result = up(backend)
    assert not result["ok"] and "900002" in result["error"] and workers(farm) == []


# ----------------------------------------------------------------------------- isolation guards

@pytest.mark.parametrize("net", [
    {"net0": "virtio=BC:24:11:00:00:01,bridge=vmbr0,firewall=1"},
    {"net0": "virtio=BC:24:11:00:00:01,bridge=vmbr990,firewall=1"},
    {"net0": "virtio=BC:24:11:00:00:01,bridge=vmbr991"},
    {"net0": "e1000=BC:24:11:00:00:01,bridge=vmbr991,firewall=1"},
    {"net0": "virtio=BC:24:11:00:00:01,bridge=vmbr991,firewall=1,tag=5"},
    {"net0": "virtio=BC:24:11:00:00:01,bridge=vmbr991,firewall=1",
     "net1": "virtio=BC:24:11:00:00:02,bridge=vmbr991,firewall=1"},
    {"net0": "virtio=BC:24:11:00:00:01,bridge=vmbr991,firewall=1", "ipconfig0": "ip=10.66.0.1/30,gw=10.66.0.2"},
    {}])
def test_nic_guard(net):
    assert pve_access.kali_nic_errors(net, KALI)


@pytest.mark.parametrize("which", ["vmid", "target_vmid"])
def test_a_second_nic_on_either_vm_stops_the_terminal(lab, which):
    backend, farm = lab
    result = up(backend)
    farm.vms[result[which]]["config"]["net1"] = "virtio=BC:24:11:00:00:09,bridge=vmbr0"
    with pytest.raises(ProxmoxBackendError, match="isolation"):
        backend.guest_exec(SCN, vmid=result["vmid"], host_id=KALI_HOST, command=["/bin/sh", "-lc", "id"])


def test_client_guard_accepts_only_the_exact_nic_and_network_file(lab):
    backend, farm = lab
    vmid = up(backend)["vmid"]
    config, write = f"{Q}/{vmid}/config", f"{Q}/{vmid}/agent/file-write"
    good_nic = {"net0": "virtio,bridge=vmbr991,firewall=1"}
    good_file = {"file": pve_access.NETPLAN_GUEST, "content": pve_access.render_netplan("ens18", "10.66.0.1")}
    with pytest.raises(PveError):
        farm._guard("PUT", config, {}, good_nic)                                # no ownership proof
    farm._owner_proof = vmid                                                    # what request_owned grants
    with pytest.raises(PveError, match="kali-lab identity"):
        farm._guard("POST", write, {}, good_file)
    farm._lab_netplan_proof = (vmid, good_file["content"])
    farm._lab_nic_proof = farm._config_proof = farm._owner_proof = vmid
    farm._guard("PUT", config, {}, good_nic)
    farm._guard("POST", write, {}, good_file)
    for bad in ({"net0": "virtio,bridge=vmbr0,firewall=1"}, {"net0": "virtio,bridge=vmbr990,firewall=1"},
                {"net0": "virtio,bridge=vmbr991"}, {"net1": good_nic["net0"]},
                {**good_nic, "net1": good_nic["net0"]}, {**good_nic, "ipconfig0": "ip=dhcp"}):
        with pytest.raises(PveError):
            farm._guard("PUT", config, {}, bad)
    gateway = good_file["content"] + "      gateway4: 10.66.0.2\n"
    for content in (gateway, good_file["content"].replace("10.66.0.1", "192.168.16.9"),
                    good_file["content"].replace("dhcp4: false", "dhcp4: true"), "x", None):
        farm._lab_netplan_proof = (vmid, content)
        with pytest.raises(PveError):
            farm._guard("POST", write, {}, {**good_file, "content": content})
    farm._lab_netplan_proof = (vmid, good_file["content"])
    farm.kali = KaliLabSettings(enabled=False)
    for method, path, data in (("PUT", config, good_nic), ("POST", write, good_file),
                               ("POST", f"{Q}/900001/clone", {"newid": 900110, "name": "cr-pending-x-abcdef123456",
                                                              "pool": "cr-range", "full": 0})):
        with pytest.raises(PveError):
            farm._guard(method, path, {}, data)


def test_templates_are_never_written(lab):
    backend, farm = lab
    up(backend)
    farm._owner_proof = farm._config_proof = farm._lab_nic_proof = 900001
    farm._delete_proof = (900001, "a" * 12)
    for method, suffix, data in (("PUT", "/config", {"net0": "virtio,bridge=vmbr991,firewall=1"}),
                                 ("POST", "/status/start", {}), ("DELETE", "", {})):
        with pytest.raises(PveError):
            farm._guard(method, f"{Q}/900001{suffix}", {}, data)


def test_an_analysis_worker_can_never_receive_a_lab_nic_or_network_file(lab):
    backend, farm = lab
    vmid = backend.up(SCN, compose())["vmid"]
    backend._kali_settings()
    owner = dict(scenario_id=SCN, host_id="worker", backend_instance="codex-20261115")
    for write in (lambda: farm.configure_lab_nic(vmid, lab_nonce="0" * 32, **owner),
                  lambda: farm.write_lab_netplan(vmid, lab_nonce="0" * 32, iface="ens18", **owner)):
        with pytest.raises(PveError, match="kali-lab VM"):
            write()
    with pytest.raises(PveError, match="kali-lab identity"):
        farm.request_owned("POST", f"{Q}/{vmid}/agent/file-write", **owner, data={
            "file": pve_access.NETPLAN_GUEST, "content": pve_access.render_netplan("ens18", "10.66.0.1")})
    assert pve_access.NETPLAN_GUEST not in farm.vms[vmid]["files"]


def test_the_network_file_needs_this_labs_nonce(lab):
    backend, farm = lab
    vmid = up(backend)["vmid"]
    with pytest.raises(PveError, match="lab nonce"):
        farm.write_lab_netplan(vmid, scenario_id=SCN, host_id=KALI_HOST, backend_instance="codex-20261115",
                               lab_nonce="0" * 32, iface="ens18")


@pytest.mark.parametrize("kind, vmid", [("qemu", 2002), ("lxc", 300), ("qemu", 900002)])
def test_an_exit_node_that_appears_after_deploy_stops_the_terminal(lab, kind, vmid):
    backend, farm = lab
    result = up(backend)
    run = lambda: backend.guest_exec(SCN, vmid=result["vmid"], host_id=KALI_HOST, command=["/bin/sh", "-lc", "id"])
    farm.external[kind][vmid] = {"net0": "virtio=A,bridge=vmbr991"}
    assert run()["stdout"] == "ran"                                 # single-homed: no way out through it
    farm.external[kind][vmid]["net1"] = "virtio=B,bridge=vmbr0"
    count = len([e for e in farm.execs if e[1][0] == "/bin/sh"])
    with pytest.raises(ProxmoxBackendError, match="isolation"):
        run()
    assert len([e for e in farm.execs if e[1][0] == "/bin/sh"]) == count
    report = backend.isolation_report(SCN, vmid=result["vmid"], host_id=KALI_HOST)
    assert any(f"VM {vmid} connects vmbr991" in detail for detail in report["details"])
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"]            # teardown still works


@pytest.mark.parametrize("permissions", [{}, {"/vms": {"VM.Audit": 0}}, {"/vms": {"VM.Clone": 1}},
                                         {"/vms": {"VM.Audit": 1}, "/vms/501": {"VM.Console": 1}}])
def test_a_token_that_cannot_see_every_vm_is_not_proof(lab, permissions):
    backend, farm = lab
    result = up(backend)
    farm.permissions = permissions
    with pytest.raises(ProxmoxBackendError, match="isolation"):
        backend.guest_exec(SCN, vmid=result["vmid"], host_id=KALI_HOST, command=["/bin/true"])
    refused = up(backend, "lab-s2")
    assert not refused["ok"] and "VM.Audit" in refused["error"] and len(workers(farm)) == 2


def test_guests_outside_the_pool_are_read_only_and_only_in_kali_mode(lab):
    backend, farm = lab
    path = f"{Q}/501/config"
    with pytest.raises(PveError):
        farm._guard("GET", path, {"current": 1}, {})
    up(backend)
    farm._guard("GET", path, {"current": 1}, {})
    farm._owner_proof = farm._config_proof = farm._lab_nic_proof = 501
    for method, suffix, data in (("PUT", "/config", {"net0": "virtio,bridge=vmbr991,firewall=1"}),
                                 ("POST", "/status/shutdown", {}), ("POST", "/agent/exec", {"command": ["id"]})):
        with pytest.raises(PveError):
            farm._guard(method, f"{Q}/501{suffix}", {}, data)


def test_ipv6_is_disabled_and_checked(lab):
    backend, farm = lab
    result = up(backend)
    for vmid in (result["vmid"], result["target_vmid"]):
        assert (vmid, ["/usr/sbin/sysctl", "-w", "net/ipv6/conf/ens18/disable_ipv6=1"]) in farm.execs
        netplan = yaml.safe_load(farm.vms[vmid]["files"][pve_access.NETPLAN_GUEST])["network"]["ethernets"]["ens18"]
        assert netplan["link-local"] == [] and netplan["accept-ra"] is False and netplan["dhcp6"] is False
    farm.ipv6 = {900102, 900103}
    refused = up(backend, "lab-s2")
    assert not refused["ok"] and "IPv6" in refused["error"] and len(workers(farm)) == 2


def test_a_default_route_fails_the_deploy_and_later_the_terminal(lab):
    backend, farm = lab
    farm.default_route = {900100, 900101}
    result = up(backend)
    assert not result["ok"] and "default route" in result["error"]
    assert workers(farm) == [] and durable(backend) == ([], [])                 # rolled back, /30 free
    farm.default_route = set()
    result = up(backend)
    farm.default_route = {result["vmid"]}
    with pytest.raises(ProxmoxBackendError, match="isolation"):
        backend.guest_exec(SCN, vmid=result["vmid"], host_id=KALI_HOST, command=["/bin/true"])


def test_guest_network_proof_fails_closed_on_unreadable_output():
    addr = {"exitcode": 0, "stdout": json.dumps([{"address": "aa", "addr_info": [
        {"family": "inet", "local": "10.66.0.1", "prefixlen": 30}]}])}
    none, bad = {"exitcode": 0, "stdout": "[]"}, {"exitcode": 1, "stdout": ""}
    assert pve_access.guest_network_errors(addr, none, none, "AA", "10.66.0.1") == []
    for args in ((bad, none, none), (addr, bad, none), (addr, none, bad)):
        assert pve_access.guest_network_errors(*args, "AA", "10.66.0.1")
    assert pve_access.guest_network_errors(addr, none, none, "AA", "10.66.0.2")
    assert pve_access.guest_network_errors(addr, none, none, "", "10.66.0.1")


# ----------------------------------------------------------------------------- ownership

def test_exec_rechecks_lab_and_owner(lab):
    backend, farm = lab
    first, second = up(backend), up(backend, "lab-s2")
    run = lambda vmid, host: backend.guest_exec(SCN, vmid=vmid, host_id=host, command=["/bin/sh", "-lc", "id"])
    assert run(first["vmid"], KALI_HOST)["stdout"] == "ran"
    assert farm.execs[-1] == (first["vmid"], ["/bin/sh", "-lc", "id"])
    before = [e for e in farm.execs if e[1][0] == "/bin/sh"]
    for vmid, host in ((second["vmid"], KALI_HOST), (first["target_vmid"], KALI_HOST), (first["vmid"], LAB)):
        with pytest.raises(ProxmoxBackendError):
            run(vmid, host)
    description = json.loads(farm.vms[first["vmid"]]["config"]["description"])
    for key, value in (("lab_nonce", "0" * 32), ("creation_nonce", "0" * 12), ("lab_role", "target"),
                       ("access_ip", "10.66.0.6"), ("template", 900000)):
        farm.vms[first["vmid"]]["config"]["description"] = json.dumps({**description, key: value})
        with pytest.raises((ProxmoxBackendError, PveError)):
            run(first["vmid"], KALI_HOST)
    assert [e for e in farm.execs if e[1][0] == "/bin/sh"] == before


def test_teardown_refuses_a_vm_with_another_nonce_and_keeps_the_subnet(lab):
    backend, farm = lab
    result = up(backend)
    config = farm.vms[result["vmid"]]["config"]
    description = json.loads(config["description"])
    config["description"] = json.dumps({**description, "creation_nonce": "0" * 12})
    outcome = backend.down_kali_lab(SCN, host_id=LAB)
    assert not outcome["ok"] and not outcome["subnet_released"]
    assert workers(farm) == [result["vmid"]]                                    # the Target is still removed
    reservations, [record] = durable(backend)
    assert [r["vmid"] for r in reservations] == [result["vmid"]] and record["state"] == "deleting"


# ----------------------------------------------------------------------------- /30 allocation + teardown

def test_subnets_are_distinct_and_teardown_frees_both_vms_and_the_subnet(lab):
    backend, farm = lab
    first, second = up(backend), up(backend, "lab-s2")
    assert (first["subnet"], second["subnet"]) == ("10.66.0.0/30", "10.66.0.4/30")
    assert len(workers(farm)) == 4
    third = up(backend, "lab-s3")
    assert third["state"] == "reservation_conflict" and len(workers(farm)) == 4     # 5-VM limit
    assert up(backend)["state"] == "reservation_conflict"                           # same lab twice

    backend._kali = KaliLabSettings(enabled=False)                                  # teardown needs no mode flag
    outcome = backend.down_kali_lab(SCN, host_id=LAB)
    assert outcome["ok"] and outcome["subnet_released"]
    assert workers(farm) == sorted([second["vmid"], second["target_vmid"]])
    reservations, labs = durable(backend)
    assert {r["host_id"] for r in reservations} == {"lab-s2-kali", "lab-s2-target"}
    assert [item["subnet"] for item in labs] == ["10.66.0.4/30"]
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"]                            # idempotent
    backend._kali = KALI
    assert up(backend, "lab-s4")["subnet"] == "10.66.0.0/30"                        # reused only after release


def drop_reservation(backend, host_id, vmid):
    with _placement_lock(backend.settings.reservation_db) as db:
        proxmox._clear_reservation(db, scenario_id=SCN, host_id=host_id, vmid=vmid)


@pytest.mark.parametrize("host, key", [(KALI_HOST, "vmid"), (TARGET_HOST, "target_vmid")])
def test_teardown_removes_a_live_vm_whose_reservation_row_is_missing(lab, host, key):
    backend, farm = lab
    result = up(backend)
    drop_reservation(backend, host, result[key])
    outcome = backend.down_kali_lab(SCN, host_id=LAB)
    assert outcome["ok"] and workers(farm) == [] and durable(backend) == ([], [])


@pytest.mark.parametrize("damage", ["owner", "identity", "delete", "left_pool"])
def test_teardown_never_reports_success_while_an_unreserved_vm_is_alive(lab, damage):
    backend, farm = lab
    result = up(backend)
    kali = result["vmid"]
    drop_reservation(backend, KALI_HOST, kali)
    config = farm.vms[kali]["config"]
    if damage == "owner":
        config["description"] = json.dumps({**json.loads(config["description"]), "reservation_owner": "0" * 32})
    elif damage == "identity":
        config.update(description="", tags="")
    elif damage == "delete":
        farm.fail_delete = {kali}
    else:
        answer = farm.answer
        farm.answer = lambda method, path, *rest: (
            {"members": [{"vmid": v} for v in farm.vms if v != kali]}
            if path == "/api2/json/pools/cr-range" else answer(method, path, *rest))
    outcome = backend.down_kali_lab(SCN, host_id=LAB)
    assert not outcome["ok"] and not outcome["subnet_released"] and outcome["state"] == "uncertain"
    assert workers(farm) == [kali]
    assert [item["subnet"] for item in durable(backend)[1]] == ["10.66.0.0/30"]


def leave_pool(farm, vmid):
    answer = farm.answer
    farm.answer = lambda method, path, *rest: (
        {"members": [{"vmid": v} for v in farm.vms if v != vmid]}
        if path == "/api2/json/pools/cr-range" else answer(method, path, *rest))


def drop_lab_row(backend):
    with _placement_lock(backend.settings.reservation_db) as db:
        db.execute("DELETE FROM pve_kali_labs WHERE scenario_id=? AND host_id=?", (SCN, LAB))
        db.commit()


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("damage", ["left_pool", "identity", "tags", "left_pool_and_identity"])
@pytest.mark.parametrize("host, key", [(KALI_HOST, "vmid"), (TARGET_HOST, "target_vmid")])
def test_missing_lab_row_must_not_turn_a_surviving_vm_into_success(lab, host, key, damage, enabled):
    """Security re-review, B3: neither database row is left and the pool census cannot attribute the VM."""
    backend, farm = lab
    result = up(backend)
    survivor = result[key]
    drop_reservation(backend, host, survivor)
    drop_lab_row(backend)
    if "left_pool" in damage:
        leave_pool(farm, survivor)
    if "identity" in damage:
        farm.vms[survivor]["config"].update(description="", tags="")
    if damage == "tags":
        farm.vms[survivor]["config"]["tags"] = ""
    if not enabled:
        backend._kali, farm.kali = KaliLabSettings(enabled=False), None
    for _ in range(2):                                              # a retry must not turn it into success
        outcome = backend.down_kali_lab(SCN, host_id=LAB)
        assert not outcome["ok"] and outcome["state"] == "uncertain" and not outcome["subnet_released"]
        assert f"VM {survivor}" in outcome["error"]
        assert workers(farm) == [survivor] and farm.vms[survivor]["status"] == "running"
    del farm.vms[survivor]                                          # an operator removed it
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"]


def test_without_records_only_an_unidentified_guest_blocks_teardown(lab):
    backend, farm = lab
    other = up(backend, "lab-s2")
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"]            # another lab's VMs are identified
    farm.vms[other["vmid"]]["config"].update(description="", tags="")
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"]            # its reservation still names it
    farm.external["lxc"][900400] = {"net0": "name=eth0,bridge=vmbr0"}
    assert not backend.down_kali_lab(SCN, host_id=LAB)["ok"]


def test_a_vmid_reused_by_another_reserved_worker_does_not_block_teardown(lab):
    backend, farm = lab
    result = up(backend)
    farm.permissions = {}
    assert not backend.down_kali_lab(SCN, host_id=LAB)["ok"]        # both VMs deleted, but not provably
    farm.permissions = {"/vms": {"VM.Audit": 1}}
    assert workers(farm) == [] and len(durable(backend)[1]) == 1
    reused = backend.up(SCN, compose())
    assert reused["ok"] and reused["vmid"] == result["vmid"]
    outcome = backend.down_kali_lab(SCN, host_id=LAB)
    assert outcome["ok"], outcome
    assert workers(farm) == [reused["vmid"]]


def test_an_incomplete_guest_list_is_not_proof_of_removal(lab):
    backend, farm = lab
    up(backend)
    farm.permissions = {}
    outcome = backend.down_kali_lab(SCN, host_id=LAB)
    assert not outcome["ok"] and "VM.Audit" in outcome["error"] and len(durable(backend)[1]) == 1
    farm.permissions = {"/vms": {"VM.Audit": 1}}
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"]
    farm.kali = None                                                # the census permission does not outlive it
    with pytest.raises(PveError):
        farm._guard("GET", f"{Q}/501/config", {"current": 1}, {})


def test_partial_teardown_keeps_the_subnet_reserved(lab):
    backend, farm = lab
    result = up(backend)
    farm.fail_delete = {result["target_vmid"]}
    outcome = backend.down_kali_lab(SCN, host_id=LAB)
    assert not outcome["ok"] and outcome["vms"]["attacker"]["ok"]
    assert workers(farm) == [result["target_vmid"]]
    reservations, labs = durable(backend)
    assert len(reservations) == 1 and len(labs) == 1
    with _placement_lock(backend.settings.reservation_db) as db, pytest.raises(AccessError, match="retained"):
        pve_access.free_kali_lab(db, SCN, LAB)


@pytest.mark.parametrize("template", [900000, 900001])
def test_a_refused_clone_rolls_the_whole_lab_back(lab, template):
    backend, farm = lab
    farm.fail_clone_of = {template: 403}
    assert not up(backend)["ok"]
    assert workers(farm) == [] and durable(backend) == ([], [])


def test_failed_compose_rolls_back(lab):
    backend, farm = lab
    farm.fail_compose = True
    result = up(backend)
    assert not result["ok"] and "compose up failed" in result["error"] and result["cleanup"]["ok"]
    assert workers(farm) == [] and durable(backend) == ([], [])


def test_an_uncertain_clone_keeps_its_reservation_and_subnet(lab):
    backend, farm = lab
    farm.fail_clone_of = {900000: 500}                  # PVE may have started the task
    result = up(backend)
    assert not result["ok"] and not result["cleanup"]["ok"]
    reservations, labs = durable(backend)
    assert [r["host_id"] for r in reservations] == [TARGET_HOST] and len(labs) == 1


def test_interrupted_build_is_recovered_from_durable_records(lab, monkeypatch):
    backend, farm = lab

    class Crash(BaseException):
        pass

    def crash(*args, **kwargs):
        raise Crash

    monkeypatch.setattr(backend, "_start_target_compose", crash)
    with pytest.raises(Crash):
        up(backend)
    assert len(workers(farm)) == 2
    assert {r["state"] for r in durable(backend)[0]} == {"clone_complete"}
    assert backend.down_kali_lab(SCN, host_id=LAB)["ok"]
    assert workers(farm) == [] and durable(backend) == ([], [])


def test_addresses_of_another_instance_are_not_reused(lab):
    backend, farm = lab
    farm.vms[900150] = {"status": "running", "config": {
        "memory": 4096, "net0": "virtio=BC:24:11:00:00:50,bridge=vmbr991,firewall=1",
        "description": json.dumps({"access_ip": "10.66.0.1"})}}
    assert up(backend)["subnet"] == "10.66.0.4/30"


def test_subnet_pool_exhaustion(tmp_path):
    small = KaliLabSettings(enabled=True, subnet_base="10.66.0.0/30")
    with _placement_lock(str(tmp_path / "r.db")) as db:
        args = dict(scenario_id=SCN, lab_nonce="n", ports=PORTS)
        lab = pve_access.allocate_kali_lab(db, small, host_id="a", kali_vmid=900100, target_vmid=900101, **args)
        assert ipaddress.IPv4Address(lab["target_ip"]) == ipaddress.IPv4Address(lab["kali_ip"]) + 1
        with pytest.raises(AccessError, match="exhausted"):
            pve_access.allocate_kali_lab(db, small, host_id="b", kali_vmid=900102, target_vmid=900103, **args)
        with pytest.raises(AccessError, match="already reserved"):
            pve_access.allocate_kali_lab(db, KALI, host_id="b", kali_vmid=900100, target_vmid=900103, **args)
        pve_access.free_kali_lab(db, SCN, "a")
        assert pve_access.kali_labs(db) == []


def test_reaper_recognizes_an_unreserved_kali_vm(lab):
    backend, farm = lab
    result = up(backend)
    with _placement_lock(backend.settings.reservation_db) as db:
        proxmox._clear_reservation(db, scenario_id=SCN, host_id=KALI_HOST, vmid=result["vmid"])
    report = backend.reap_orphans(apply=True)
    assert report["reaped"] == [result["vmid"]] and workers(farm) == [result["target_vmid"]]


@pytest.mark.parametrize("ports", [None, [], [{**PORTS[0], "service": "nope"}], [{**PORTS[0], "port": 0}],
                                   [{**PORTS[0], "protocol": "icmp"}], PORTS * 2, [{**PORTS[0], "host_ip": "0.0.0.0"}]])
def test_invalid_target_ports_are_refused_before_any_write(lab, ports):
    backend, farm = lab
    with pytest.raises(ProxmoxBackendError):
        up(backend, target_ports=ports)
    assert not farm.records


def test_compose_proof_rejects_extra_exposure():
    _, parsed = proxmox._normalize_compose(compose(), SCN)
    _, document = pve_access.kali_target_compose(parsed, SCN, "10.66.0.2", PORTS)
    port = {"host_ip": "10.66.0.2", "published": "8080", "target": 8080, "protocol": "tcp"}
    document["services"]["web"]["ports"] = [port]
    check = lambda: pve_access.kali_compose_errors(document, "10.66.0.2", PORTS)
    assert check() == []
    document["services"]["web"]["ports"] = [{**port, "host_ip": "0.0.0.0"}]
    assert check()
    document["services"]["web"]["ports"] = [port]
    document["services"]["db"]["ports"] = [{**port, "published": "5432"}]
    assert check()
    document["services"]["db"].pop("ports")
    document["services"]["db"]["networks"] = ["internal", "cr-pub-web"]
    assert check()
    document["services"]["db"].update(networks=["internal"], privileged=True)
    assert check()
