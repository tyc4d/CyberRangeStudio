"""Training (student SSH) access layer: isolation branch, client guard, deploy/teardown paths.

No PVE, QGA, Docker or network calls: every PVE response and guest command is faked.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from app.deploy.backends import proxmox, pve_access
from app.deploy.backends.proxmox import OWNER, ProxmoxBackend, ProxmoxBackendError, _placement_lock
from app.deploy.backends.pve_access import AccessError, AccessSettings
from app.deploy.pve_client import PveClient, PveError, PveSettings

SCENARIO = "train-scn"
HOST = "worker"
VMID = 900101
NONCE = "abcdef123456"
IP = "10.99.0.3"
MAC = "BC:24:11:AA:BB:CC"
IFACE = "ens18"
PROJECT = f"cr-demo-{SCENARIO}"
# Farm-global IP registry shared by every "instance" in these tests; emptied before each test.
REGISTRY = Path(tempfile.mkdtemp(prefix="cr-access-registry-")) / "registry.sqlite3"
ACCESS = AccessSettings(enabled=True, bridge="vmbr991", subnet="10.99.0.0/24", bastion_ip="10.99.0.2",
                        registry=str(REGISTRY))
OWNER_A = "a" * 32
JUMP_HOSTCONFIG = {
    "Privileged": False, "CapDrop": ["ALL"],
    "CapAdd": ["CAP_CHOWN", "CAP_SETUID", "CAP_SETGID", "CAP_SYS_CHROOT", "CAP_AUDIT_WRITE", "CAP_NET_BIND_SERVICE"],
    "SecurityOpt": ["no-new-privileges:true"], "Sysctls": {"net.ipv4.ip_forward": "0"},
    "PidMode": "", "IpcMode": "private", "UsernsMode": "", "UTSMode": "", "NetworkMode": f"cr-demo-train-scn-cr-access",
    "Devices": [], "Binds": None,
    "Mounts": [{"Type": "bind", "Source": "/opt/cr-runtime/access/authorized_keys",
                "Target": "/etc/cr-jump/authorized_keys", "ReadOnly": True}],
    "PortBindings": {"22/tcp": [{"HostIp": "10.99.0.3", "HostPort": "2222"}]},
}
UNIT_SHOW = ("UnitFileState=enabled\nActiveState=active\nBefore=docker.service network-pre.target shutdown.target\n"
             "ExecStart={ path=/usr/sbin/nft ; argv[]=/usr/sbin/nft -f /opt/cr-runtime/access/cr-access.nft ; "
             "ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }\n")


@pytest.fixture(autouse=True)
def _fresh_registry():
    REGISTRY.unlink(missing_ok=True)
    yield
PUBKEY = "ssh-ed25519 " + "A" * 68
LAB_OPTS = {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}


# ----------------------------------------------------------------------------- fixtures

def source_compose() -> str:
    return yaml.safe_dump({
        "name": PROJECT,
        "services": {
            "attacker": {"image": "alpine:3.22", "networks": ["external"]},
            "web": {"image": "nginx:1", "networks": ["external", "internal"], "ports": ["127.0.0.1:8080:80"]},
            "db": {"image": "postgres:16", "networks": ["internal"]},
        },
        "networks": {
            "external": {"name": f"{PROJECT}-external", "internal": True, "driver_opts": dict(LAB_OPTS)},
            "internal": {"name": f"{PROJECT}-internal", "internal": True, "driver_opts": dict(LAB_OPTS)},
        },
    })


def training_description(**overrides):
    description = {"created_by": OWNER, "scenario_id": SCENARIO, "host_id": HOST, "role": "worker",
                   "template": 900000, "backend_instance": "codex-20261115", "creation_nonce": NONCE,
                   "deploy_mode": "training", "access_ip": IP}
    description.update(overrides)
    return json.dumps(description)


def training_config(**overrides):
    config = {"name": f"cr-{SCENARIO}-worker",
              "tags": f"cyberrange;cr-scn-{SCENARIO};cr-role-worker;cr-inst-codex-20261115",
              "description": training_description(),
              "net0": f"virtio={MAC},bridge=vmbr991,firewall=1", "ipconfig0": f"ip={IP}/24"}
    config.update(overrides)
    return config


class FarmClient:
    """GET-only PVE fake for one training worker."""

    def __init__(self, config=None, *, firewall_options=None, rules=None, ipset=None,
                 datacenter=None, status="running"):
        self.config = config or training_config()
        self.firewall_options = firewall_options if firewall_options is not None else dict(pve_access.FIREWALL_OPTIONS)
        self.rules = rules if rules is not None else [{**pve_access.firewall_rule(ACCESS), "pos": 0}]
        self.ipset = ipset if ipset is not None else [{"cidr": IP}]
        self.datacenter = datacenter if datacenter is not None else {"enable": 1}
        self.status = status
        self.access = None

    def request(self, method, path, **kwargs):
        assert method == "GET", (method, path)
        base = f"/api2/json/nodes/pve4-bbf/qemu/{VMID}"
        table = {
            "/api2/json/pools/cr-range": {"members": [{"vmid": 900000}, {"vmid": VMID}]},
            f"{base}/config": dict(self.config),
            f"{base}/status/current": {"status": self.status},
            f"{base}/firewall/options": self.firewall_options,
            f"{base}/firewall/rules": self.rules,
            f"{base}/firewall/ipset/ipfilter-net0": self.ipset,
        }
        if path == "/api2/json/cluster/firewall/options":
            if isinstance(self.datacenter, Exception):
                raise self.datacenter
            return {"data": self.datacenter}
        if path in table:
            return {"data": table[path]}
        raise AssertionError(f"unexpected API request: {method} {path}")


def guest_compose_config(*, target_networks=None, web_ports=None, jump_caps=None, internal_lab=True,
                         jump_ports=None, jump_extra=None):
    access_name = f"{PROJECT}-cr-access"
    return {
        "name": PROJECT,
        "services": {
            "attacker": {"networks": {"external": None}},
            "web": {"networks": target_networks or {"external": None, "internal": None},
                    **({"ports": web_ports} if web_ports else {})},
            "db": {"networks": {"internal": None}},
            "cr-jump": {"networks": {"cr-access": None, "external": None},
                        "ports": jump_ports if jump_ports is not None else
                        [{"mode": "ingress", "host_ip": IP, "target": 22, "published": "2222", "protocol": "tcp"}],
                        "cap_drop": ["ALL"],
                        "cap_add": jump_caps or ["CHOWN", "SETUID", "SETGID", "SYS_CHROOT", "AUDIT_WRITE",
                                                 "NET_BIND_SERVICE"],
                        "security_opt": ["no-new-privileges:true"], "sysctls": {"net.ipv4.ip_forward": "0"},
                        "volumes": [{"type": "bind", "source": "/opt/cr-runtime/access/authorized_keys",
                                     "target": "/etc/cr-jump/authorized_keys", "read_only": True,
                                     "bind": {"create_host_path": True}}],
                        **(jump_extra or {})},
        },
        "networks": {
            "external": {"name": f"{PROJECT}-external", "internal": internal_lab, "driver_opts": dict(LAB_OPTS)},
            "internal": {"name": f"{PROJECT}-internal", "internal": True, "driver_opts": dict(LAB_OPTS)},
            "cr-access": {"name": access_name, "driver": "bridge", "internal": False,
                          "driver_opts": {pve_access.MASQ_OPT: "false",
                                          pve_access.BRIDGE_NAME_OPT: pve_access.ACCESS_DOCKER_BRIDGE}},
        },
    }


def nft_listing(iface=IFACE, ip=IP):
    """Shaped exactly like real `nft -j list table inet cr_access` output (nftables 1.1.3)."""
    rows = [{"metainfo": {"version": "1.1.3", "json_schema_version": 1}},
            {"table": {"family": "inet", "name": "cr_access", "handle": 9}}]
    for handle, chain in enumerate(("input", "forward", "output"), start=1):
        rows.append({"chain": {"family": "inet", "table": "cr_access", "name": chain, "handle": handle,
                               "type": "filter", "hook": chain, "prio": -10, "policy": "accept"}})
    handle = 10
    for chain, exprs in pve_access.expected_nft_rules(iface, ip).items():
        for expr in exprs:
            rows.append({"rule": {"family": "inet", "table": "cr_access", "chain": chain, "handle": handle,
                                  "expr": expr}})
            handle += 1
    return json.dumps({"nftables": rows})


class Guest:
    """Answers the exact guest commands the training report issues."""

    def __init__(self, compose=None, *, default_routes=None, addresses=None, nft=None, access_members=None,
                 lab_internal=True, links=None, unit=None, hostconfig=None):
        self.unit = UNIT_SHOW if unit is None else unit
        self.hostconfig = JUMP_HOSTCONFIG if hostconfig is None else hostconfig
        self.compose = compose or guest_compose_config()
        self.default_routes = default_routes if default_routes is not None else []
        self.addresses = addresses if addresses is not None else [{"ifname": IFACE, "addr_info": [{"local": IP}]}]
        self.nft = nft
        self.access_members = access_members or [f"{PROJECT}-cr-jump"]
        self.lab_internal = lab_internal
        self.links = links if links is not None else [{"ifname": "lo", "address": "00:00:00:00:00:00"},
                                                      {"ifname": IFACE, "address": MAC.lower()}]
        self.commands = []

    def __call__(self, vmid, command, *, scenario_id, host_id, timeout=60):
        self.commands.append(command)
        ok = lambda out: {"exitcode": 0, "stdout": out if isinstance(out, str) else json.dumps(out), "stderr": ""}
        if command[:3] == ["/usr/sbin/ip", "-j", "link"]:
            return ok(self.links)
        if command[:5] == ["/usr/sbin/ip", "-j", "-4", "route", "show"]:
            return ok(self.default_routes)
        if command[:5] == ["/usr/sbin/ip", "-j", "-4", "addr", "show"]:
            return ok(self.addresses)
        if command[:2] == ["/usr/bin/systemctl", "show"]:
            return ok(self.unit)
        if command[:3] == ["/usr/bin/docker", "inspect", "--format"]:
            return ok(self.hostconfig)
        if command[0] == "/usr/sbin/nft":
            return {"exitcode": 1, "stdout": "", "stderr": "no table"} if self.nft is False else ok(self.nft or nft_listing())
        if "config" in command and command[0].endswith("docker"):
            return ok(self.compose)
        if command[:3] == ["/usr/bin/docker", "network", "inspect"]:
            name = command[-1]
            if name.endswith("-cr-access"):
                return ok({"Name": name, "Driver": "bridge", "Internal": False,
                           "Options": {pve_access.MASQ_OPT: "false",
                                       pve_access.BRIDGE_NAME_OPT: pve_access.ACCESS_DOCKER_BRIDGE},
                           "Containers": {str(i): {"Name": member} for i, member in enumerate(self.access_members)}})
            internal = self.lab_internal or not name.endswith("-external")
            return ok({"Name": name, "Driver": "bridge", "Internal": internal, "Options": dict(LAB_OPTS)})
        raise AssertionError(f"unexpected guest command {command}")


def settings_for(db_path, mode="live") -> PveSettings:
    return PveSettings(base_url="https://192.0.2.1:8006", fingerprint="0" * 64, token_id="unit-test",
                       token_secret="unit-test", mode=mode, reservation_db=str(db_path), task_poll_interval=0.0)


def reserve_with_lease(db_path, *, nonce=NONCE, ip=IP, lease=True):
    with _placement_lock(str(db_path)) as db:
        proxmox._persist_reservation(db, scenario_id=SCENARIO, host_id=HOST, vmid=VMID, state="active",
                                     provisional_name=f"cr-pending-{SCENARIO}-{nonce}",
                                     source_metadata={"source_sha256": "a" * 64, "source_commit": "c", "host_id": "h"},
                                     recovery_identity=proxmox._recovery_identity(SCENARIO, HOST, nonce))
        if lease:
            pve_access.ensure_schema(db)
            db.execute("INSERT INTO pve_access_leases VALUES(?,?,?,?,?,?,?,?,?)",
                       (VMID, ip, SCENARIO, HOST, PUBKEY, "SHA256:x", "2099-01-01T00:00:00+00:00", "active", "now"))
            db.commit()


def training_backend(tmp_path, client=None, guest=None, access=ACCESS, lease=True):
    db_path = tmp_path / "r.db"
    reserve_with_lease(db_path, lease=lease)
    backend = ProxmoxBackend(settings_for(db_path), client=client or FarmClient(), access=access)
    backend._guest_exec = guest or Guest()
    return backend


def report(backend):
    return backend.isolation_report(SCENARIO, vmid=VMID, host_id=HOST)


# ----------------------------------------------------------------------------- isolation_report: training branch

def test_training_worker_with_exactly_one_access_nic_is_isolated(tmp_path):
    result = report(training_backend(tmp_path))
    assert result["checked"] and result["isolated"], result["details"]
    assert result["evidence"]["deploy_mode"] == "training" and result["evidence"]["vm_nics"] == ["net0"]
    access = [item for item in result["evidence"]["docker_networks"] if item.get("access")]
    assert access == [{"name": f"{PROJECT}-cr-access", "internal": False, "driver": "bridge",
                       "isolated_gateway": False, "access": True, "containers": [f"{PROJECT}-cr-jump"]}]
    assert all(item["internal"] and item["isolated_gateway"]
               for item in result["evidence"]["docker_networks"] if not item.get("access"))


def test_training_worker_with_a_second_nic_fails(tmp_path):
    client = FarmClient(training_config(net1="virtio=BC:24:11:00:00:01,bridge=vmbr0,firewall=1"))
    result = report(training_backend(tmp_path, client))
    assert result["checked"] and not result["isolated"]
    assert any("exactly one NIC" in detail for detail in result["details"])


@pytest.mark.parametrize("net0", [
    f"virtio={MAC},bridge=vmbr990,firewall=1",           # analysis bridge
    f"virtio={MAC},bridge=vmbr0,firewall=1",             # host LAN
    f"virtio={MAC},bridge=vmbr991",                      # firewall hook off
    f"virtio={MAC},bridge=vmbr991,firewall=1,tag=5",     # unexpected option
    f"e1000={MAC},bridge=vmbr991,firewall=1",
])
def test_training_nic_on_wrong_bridge_or_without_firewall_fails(tmp_path, net0):
    result = report(training_backend(tmp_path, FarmClient(training_config(net0=net0))))
    assert not result["isolated"]


@pytest.mark.parametrize("ipconfig", [f"ip={IP}/24,gw=10.99.0.1", "ip=10.99.0.11/24", "ip=dhcp"])
def test_training_nic_with_gateway_or_other_address_fails(tmp_path, ipconfig):
    result = report(training_backend(tmp_path, FarmClient(training_config(ipconfig0=ipconfig))))
    assert not result["isolated"]


def test_target_network_not_internal_fails(tmp_path):
    guest = Guest(guest_compose_config(internal_lab=False), lab_internal=False)
    result = report(training_backend(tmp_path, guest=guest))
    assert not result["isolated"]
    assert any("not internal" in detail or "not bridge/internal/isolated" in detail for detail in result["details"])


def test_target_network_internal_but_not_isolated_gateway_fails(tmp_path):
    compose = guest_compose_config()
    compose["networks"]["internal"]["driver_opts"] = {}
    guest = Guest(compose)
    original = guest.__call__

    def without_isolation(vmid, command, **kwargs):
        result = original(vmid, command, **kwargs)
        if command[:3] == ["/usr/bin/docker", "network", "inspect"] and command[-1].endswith("-internal"):
            body = json.loads(result["stdout"]); body["Options"] = {}
            result = {**result, "stdout": json.dumps(body)}
        return result

    result = report(training_backend(tmp_path, guest=without_isolation))
    assert not result["isolated"]
    assert any("not bridge/internal/isolated" in detail for detail in result["details"])


def test_target_on_access_network_fails(tmp_path):
    guest = Guest(guest_compose_config(target_networks={"internal": None, "cr-access": None}),
                  access_members=[f"{PROJECT}-cr-jump", f"{PROJECT}-web"])
    result = report(training_backend(tmp_path, guest=guest))
    assert not result["isolated"]
    assert any("target service web is attached to the access network" in d for d in result["details"])
    assert any("holding only cr-jump" in d for d in result["details"])


def test_target_publishing_a_port_fails(tmp_path):
    guest = Guest(guest_compose_config(web_ports=[{"host_ip": IP, "target": 80, "published": "80"}]))
    result = report(training_backend(tmp_path, guest=guest))
    assert not result["isolated"] and any("publishes a port" in d for d in result["details"])


@pytest.mark.parametrize("jump_ports", [
    [],
    [{"host_ip": "0.0.0.0", "target": 22, "published": "2222", "protocol": "tcp"}],
    [{"host_ip": IP, "target": 22, "published": "2222", "protocol": "tcp"},
     {"host_ip": IP, "target": 8080, "published": "8080", "protocol": "tcp"}],
])
def test_jump_publishing_anything_but_its_ssh_port_on_the_access_ip_fails(tmp_path, jump_ports):
    result = report(training_backend(tmp_path, guest=Guest(guest_compose_config(jump_ports=jump_ports))))
    assert not result["isolated"]


def test_jump_with_net_admin_fails(tmp_path):
    guest = Guest(guest_compose_config(jump_caps=["SETUID", "NET_ADMIN"]))
    assert not report(training_backend(tmp_path, guest=guest))["isolated"]


@pytest.mark.parametrize("guest_kwargs", [
    {"default_routes": [{"dst": "default", "gateway": "10.99.0.1"}]},
    {"addresses": [{"ifname": IFACE, "addr_info": [{"local": IP}, {"local": "192.168.16.50"}]}]},
    {"nft": False},
    {"nft": json.dumps({"nftables": []})},
    {"links": [{"ifname": IFACE, "address": "bc:24:11:00:00:99"}]},
])
def test_guest_route_address_or_filter_problems_fail(tmp_path, guest_kwargs):
    assert not report(training_backend(tmp_path, guest=Guest(**guest_kwargs)))["isolated"]


@pytest.mark.parametrize("client_kwargs", [
    {"firewall_options": {**pve_access.FIREWALL_OPTIONS, "policy_out": "ACCEPT"}},
    {"firewall_options": {**pve_access.FIREWALL_OPTIONS, "enable": 0}},
    {"rules": []},
    {"rules": [pve_access.firewall_rule(ACCESS), {"type": "out", "action": "ACCEPT", "enable": 1}]},
    {"rules": [{**pve_access.firewall_rule(ACCESS), "source": "0.0.0.0/0"}]},
    {"ipset": [{"cidr": IP}, {"cidr": "10.99.0.11"}]},
    {"datacenter": {"enable": 0}},
    {"datacenter": PveError("HTTP 403: Permission check failed (/, Sys.Audit)")},
])
def test_hypervisor_firewall_must_be_exact_and_provably_on(tmp_path, client_kwargs):
    result = report(training_backend(tmp_path, FarmClient(**client_kwargs)))
    assert not result["isolated"]


def test_ownership_nonce_mismatch_fails(tmp_path):
    client = FarmClient(training_config(description=training_description(creation_nonce="999999999999")))
    result = report(training_backend(tmp_path, client))
    assert not result["isolated"] and any("creation nonce" in d for d in result["details"])


@pytest.mark.parametrize("lease", [False])
def test_missing_lease_fails(tmp_path, lease):
    assert not report(training_backend(tmp_path, lease=lease))["isolated"]


def test_lease_ip_disagreeing_with_pve_description_fails(tmp_path):
    client = FarmClient(training_config(description=training_description(access_ip="10.99.0.77")))
    assert not report(training_backend(tmp_path, client))["isolated"]


def test_training_worker_is_never_isolated_when_training_is_disabled(tmp_path):
    disabled = AccessSettings(enabled=False, bridge="vmbr991", subnet="10.99.0.0/24", bastion_ip="10.99.0.2")
    result = report(training_backend(tmp_path, access=disabled))
    assert not result["isolated"] and any("disabled" in d for d in result["details"])


def test_unknown_deploy_mode_marker_fails(tmp_path):
    client = FarmClient(training_config(description=training_description(deploy_mode="open")))
    assert not report(training_backend(tmp_path, client))["isolated"]


def test_analysis_worker_with_a_nic_is_still_rejected_by_the_unchanged_analysis_branch(tmp_path):
    analysis_description = json.loads(training_description())
    analysis_description.pop("deploy_mode"); analysis_description.pop("access_ip")
    client = FarmClient(training_config(description=json.dumps(analysis_description)))
    backend = training_backend(tmp_path, client)
    backend._training_isolation_report = Mock(side_effect=AssertionError("analysis must not use training"))
    result = report(backend)
    assert result == {"isolated": False, "checked": True,
                      "evidence": {"backend": "proxmox", "vmid": VMID, "vm_has_nic": True, "vm_nics": ["net0"]},
                      "details": ["worker VM has a configured NIC"]}


# ----------------------------------------------------------------------------- client guard

def guard_client(access=None) -> PveClient:
    client = PveClient.__new__(PveClient)
    client.settings = SimpleNamespace(mode="live")
    if access is not None:
        client.access = access
    return client


CONFIG = f"/api2/json/nodes/pve4-bbf/qemu/{VMID}/config"
FW = f"/api2/json/nodes/pve4-bbf/qemu/{VMID}/firewall"
BASTION = "/api2/json/nodes/pve4-bbf/qemu/900002/agent"


def test_analysis_client_refuses_every_training_endpoint():
    client = guard_client()
    client._training_nic_proof = (VMID, "virtio,bridge=vmbr991,firewall=1", f"ip={IP}/24")
    client._owner_proof = VMID
    client._bastion_proof = 900002
    attempts = [
        ("PUT", CONFIG, {"net0": "virtio,bridge=vmbr991,firewall=1", "ipconfig0": f"ip={IP}/24"}),
        ("PUT", f"{FW}/options", dict(pve_access.FIREWALL_OPTIONS)),
        ("POST", f"{FW}/rules", pve_access.firewall_rule(ACCESS)),
        ("POST", f"{BASTION}/file-write", {"file": pve_access.bastion_staging_file(OWNER_A), "content": "x"}),
        ("POST", f"/api2/json/nodes/pve4-bbf/qemu/{VMID}/agent/file-write",
         {"file": pve_access.JUMP_KEYS_GUEST, "content": "x"}),
    ]
    for method, path, data in attempts:
        with pytest.raises(PveError):
            client._guard(method, path, {}, data)
    for path in ("/api2/json/cluster/firewall/options", f"{FW}/options", f"{BASTION}/exec-status"):
        with pytest.raises(PveError):
            client._guard("GET", path, {}, {})


def test_disabled_access_settings_do_not_unlock_training_endpoints():
    client = guard_client(AccessSettings(enabled=False, bridge="vmbr991", subnet="10.99.0.0/24", bastion_ip="10.99.0.2"))
    client._owner_proof = VMID
    with pytest.raises(PveError):
        client._guard("PUT", f"{FW}/options", {}, dict(pve_access.FIREWALL_OPTIONS))


def test_training_client_accepts_only_the_exact_single_nic():
    client = guard_client(ACCESS)
    good = {"net0": "virtio,bridge=vmbr991,firewall=1", "ipconfig0": f"ip={IP}/24"}
    client._training_nic_proof = (VMID, good["net0"], good["ipconfig0"])
    client._guard("PUT", CONFIG, {}, good)
    for bad in ({**good, "ipconfig0": f"ip={IP}/24,gw=10.99.0.1"},
                {**good, "net0": "virtio,bridge=vmbr0,firewall=1"},
                {**good, "net0": "virtio,bridge=vmbr991"},
                {**good, "ipconfig0": "ip=10.99.0.2/24"},           # bastion address
                {**good, "ipconfig0": "ip=192.168.16.9/24"}):
        client._training_nic_proof = (VMID, bad["net0"], bad["ipconfig0"])
        with pytest.raises(PveError):
            client._guard("PUT", CONFIG, {}, bad)
    client._training_nic_proof = None
    with pytest.raises(PveError):
        client._guard("PUT", CONFIG, {}, good)
    client._config_proof = VMID                                  # even with clone-config proof,
    with pytest.raises(PveError, match="not allowlisted"):       # net1 never passes either guard
        client._guard("PUT", CONFIG, {}, {"net1": "virtio,bridge=vmbr991,firewall=1"})


def test_training_client_firewall_writes_are_exact_and_need_owner_proof():
    client = guard_client(ACCESS)
    with pytest.raises(PveError, match="ownership"):
        client._guard("PUT", f"{FW}/options", {}, dict(pve_access.FIREWALL_OPTIONS))
    client._owner_proof = VMID
    client._guard("PUT", f"{FW}/options", {}, dict(pve_access.FIREWALL_OPTIONS))
    client._guard("POST", f"{FW}/ipset", {}, {"name": "ipfilter-net0"})
    client._guard("POST", f"{FW}/ipset/ipfilter-net0", {}, {"cidr": IP})
    client._guard("POST", f"{FW}/rules", {}, pve_access.firewall_rule(ACCESS))
    for method, path, data in (
            ("PUT", f"{FW}/options", {**pve_access.FIREWALL_OPTIONS, "policy_out": "ACCEPT"}),
            ("POST", f"{FW}/ipset/ipfilter-net0", {"cidr": "0.0.0.0/0"}),
            ("POST", f"{FW}/rules", {**pve_access.firewall_rule(ACCESS), "source": "0.0.0.0/0"}),
            ("POST", f"{FW}/rules", {**pve_access.firewall_rule(ACCESS), "type": "out"}),
            ("DELETE", f"{FW}/rules/0", {}),
            ("PUT", "/api2/json/cluster/firewall/options", {"enable": 0})):
        with pytest.raises(PveError):
            client._guard(method, path, {}, data)


def test_bastion_writes_are_limited_to_this_instances_key_file_and_fixed_commands():
    client = guard_client(ACCESS)
    staged = pve_access.bastion_staging_file(OWNER_A)
    final = pve_access.bastion_keys_file(OWNER_A)
    with pytest.raises(PveError, match="bastion ownership"):
        client._guard("POST", f"{BASTION}/file-write", {}, {"file": staged, "content": "x"})
    client._bastion_proof = 900002
    client._guard("POST", f"{BASTION}/file-write", {}, {"file": staged, "content": "x"})
    for command in (*pve_access.bastion_install_commands(OWNER_A),
                    *pve_access.bastion_readback_commands(OWNER_A).values(),
                    list(pve_access.BASTION_KEYS_COMMAND)):
        client._guard("POST", f"{BASTION}/exec", {}, {"command": command})
    for data in ({"file": "/etc/ssh/sshd_config", "content": "x"}, {"file": "/root/.ssh/authorized_keys", "content": "x"},
                 {"file": final, "content": "x"},                                   # never the live file directly
                 {"file": "/etc/cr-bastion/keys.d/../../shadow.new", "content": "x"},
                 {"file": "/etc/cr-bastion/keys.d/" + "A" * 32 + ".keys.new", "content": "x"}):
        with pytest.raises(PveError):
            client._guard("POST", f"{BASTION}/file-write", {}, data)
    for command in (["/bin/sh", "-c", "id"],
                    ["/usr/bin/mv", "-f", pve_access.bastion_staging_file("b" * 32), final],   # other instance's file
                    ["/usr/bin/mv", "-f", staged, "/etc/ssh/sshd_config"],
                    ["/usr/bin/sha256sum", "/etc/shadow"],
                    ["/usr/bin/chmod", "0666", staged], ["/usr/bin/chmod", "0644", "/etc/shadow"],
                    ["/usr/bin/chmod", "-R", "0644", staged], ["/usr/bin/chmod", "0644", staged, final],
                    ["/usr/bin/stat", "-c", "%n", final], ["/usr/bin/stat", "-c", "%a %U:%G", "/etc/shadow"],
                    [*pve_access.BASTION_KEYS_COMMAND, "extra"]):
        with pytest.raises(PveError):
            client._guard("POST", f"{BASTION}/exec", {}, {"command": command})
    with pytest.raises(PveError):   # the bastion is never a worker: no start/stop/delete through any path
        client._guard("POST", "/api2/json/nodes/pve4-bbf/qemu/900002/status/stop", {}, {})


# ----------------------------------------------------------------------------- settings, keys, leases, compose

@pytest.mark.parametrize("overrides", [
    {"bridge": "vmbr990"}, {"bridge": "vmbr0"}, {"bridge": "eth0"}, {"subnet": "8.8.8.0/24"},
    {"subnet": "10.0.0.0/8"}, {"bastion_ip": "10.98.0.2"}, {"bastion_ip": "10.99.0.0"},
    {"jump_image": "x; rm -rf /"}, {"key_ttl_hours": 0}, {"registry": ""}, {"registry": "relative/reg.db"},
])
def test_access_settings_fail_closed(overrides):
    with pytest.raises(AccessError):
        AccessSettings(**{**ACCESS.__dict__, **overrides}).validate()


def test_pool_excludes_gateway_slot_and_bastion():
    pool = ACCESS.pool()
    assert "10.99.0.1" not in pool and "10.99.0.2" not in pool and pool[0] == IP and len(pool) == 252


def test_student_key_is_ephemeral_ed25519_and_renders_restricted_lines():
    key = pve_access.generate_student_key(f"cr-lab-{VMID}")
    assert key.private_key.startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
    assert key.public_key.startswith("ssh-ed25519 ") and key.fingerprint.startswith("SHA256:")
    jump = pve_access.render_jump_authorized_keys(key.public_key, "2026-12-04T10:00:00+00:00", VMID)
    assert jump.startswith('restrict,pty,expiry-time="202612041000Z" ssh-ed25519 ')
    bastion = pve_access.render_bastion_authorized_keys([
        {"vmid": VMID, "ip": IP, "public_key": key.public_key, "expires_at": "2026-12-04T10:00:00+00:00",
         "state": "active"},
        {"vmid": 900102, "ip": "10.99.0.11", "public_key": PUBKEY, "expires_at": "2026-12-04T10:00:00+00:00",
         "state": "revoke_pending"}])
    lines = [line for line in bastion.splitlines() if not line.startswith("#")]
    assert lines == [f'restrict,port-forwarding,permitopen="{IP}:2222",expiry-time="202612041000Z" '
                     f'{key.public_key} cr-lease-{VMID}']


def test_lease_allocation_is_unique_and_revoke_pending_keeps_the_address(tmp_path):
    key = pve_access.StudentKey(private_key="x", public_key=PUBKEY, fingerprint="SHA256:x")
    small = AccessSettings(enabled=True, bridge="vmbr991", subnet="10.99.0.0/29", bastion_ip="10.99.0.2",
                           registry=str(REGISTRY))
    with _placement_lock(str(tmp_path / "r.db")) as db:
        first = pve_access.allocate_lease(db, small, vmid=900101, scenario_id="a", host_id="w", key=key)
        second = pve_access.allocate_lease(db, small, vmid=900102, scenario_id="b", host_id="w", key=key)
        assert first["ip"] != second["ip"]
        with pytest.raises(AccessError, match="already holds"):
            pve_access.allocate_lease(db, small, vmid=900101, scenario_id="a", host_id="w", key=key)
        pve_access.mark_revoke_pending(db, 900101)
        for vmid in (900103, 900104):
            pve_access.allocate_lease(db, small, vmid=vmid, scenario_id=str(vmid), host_id="w", key=key)
        with pytest.raises(AccessError, match="exhausted"):     # .3-.6 used; .3 still revoke_pending
            pve_access.allocate_lease(db, small, vmid=900105, scenario_id="e", host_id="w", key=key)


def test_training_compose_adds_only_the_jump_and_keeps_targets_isolated():
    _, parsed = proxmox._normalize_compose(source_compose(), SCENARIO)
    rendered, document = pve_access.training_compose(parsed, SCENARIO, ACCESS, IP)
    services, networks = document["services"], document["networks"]
    assert set(services) == {"attacker", "web", "db", "cr-jump"}
    assert services["cr-jump"]["networks"] == ["cr-access", "external"]     # attacker's vantage only
    assert services["cr-jump"]["ports"] == [f"{IP}:2222:22/tcp"]
    assert "NET_ADMIN" not in services["cr-jump"]["cap_add"] and services["cr-jump"]["cap_drop"] == ["ALL"]
    for name in ("attacker", "web", "db"):
        assert "ports" not in services[name] and "cr-access" not in services[name]["networks"]
    for name in ("external", "internal"):
        assert networks[name]["internal"] is True and networks[name]["driver_opts"] == LAB_OPTS
    assert networks["cr-access"]["driver_opts"] == {pve_access.MASQ_OPT: "false",
                                                   pve_access.BRIDGE_NAME_OPT: "cr-acc0"}
    assert yaml.safe_load(rendered) == document


@pytest.mark.parametrize("mutate", [
    lambda c: c["services"].pop("attacker"),
    lambda c: c["services"].__setitem__("cr-jump", {"networks": ["external"]}),
    lambda c: c["networks"].__setitem__("cr-access", {"internal": True, "driver_opts": dict(LAB_OPTS)}),
    lambda c: c["services"]["web"].__setitem__("ports", ["80:80"]),
    lambda c: c["networks"]["internal"].__setitem__("internal", False),
])
def test_training_compose_rejects_reserved_names_missing_attacker_or_exposed_targets(mutate):
    _, parsed = proxmox._normalize_compose(source_compose(), SCENARIO)
    mutate(parsed)
    with pytest.raises(AccessError):
        pve_access.training_compose(parsed, SCENARIO, ACCESS, IP)


def test_guest_nft_drops_everything_on_the_access_nic_except_the_dnat_to_the_jump():
    ruleset = pve_access.render_guest_nft(IFACE, IP)
    assert 'iifname "ens18" oifname "cr-acc0" tcp dport 22 ct status dnat' in ruleset
    assert f"ct original ip daddr {IP} ct original proto-dst 2222 accept" in ruleset
    assert ruleset.count('oifname "ens18" drop') == 2 and 'iifname "ens18" drop' in ruleset
    with pytest.raises(AccessError):
        pve_access.render_guest_nft('ens18"; flush ruleset', IP)


# ----------------------------------------------------------------------------- training deploy + teardown paths

class DeployClient:
    def __init__(self):
        self.records = []
        self.configured = None
        self.access = None

    def configure_creating_clone(self, vmid, **kwargs):
        self.configured = kwargs["data"]


def deploy_backend(tmp_path, *, isolation_ok=True):
    backend = ProxmoxBackend(settings_for(tmp_path / "r.db"), client=DeployClient(), access=ACCESS)
    order = []
    ready = {"ok": True, "checks": {"template_source": {"source_sha256": "a" * 64, "source_commit": "c",
                                                       "host_id": "h"}, "bridge_v1": {"ok": True}}}
    backend.preflight = Mock(return_value=ready)
    backend.training_preflight = Mock(return_value={"ok": True})
    backend.bridge_v1_report = Mock(return_value={"checked": True, "ok": True})
    backend._next_vmid = Mock(return_value=VMID)
    backend._clone_worker = Mock()
    backend._configure_training_network = Mock(side_effect=lambda *a, **k: order.append("network"))
    backend._assert_owned = Mock(return_value=training_config())
    backend._owned_write = Mock()
    backend._wait_qga = Mock()
    written = {}

    def guest_write(vmid, path, content, scenario_id, host_id):
        written[path] = content
        order.append(f"write:{path}")
    backend._guest_write = guest_write
    backend._guest_exec = Mock(side_effect=lambda vmid, command, **k: order.append(
        "compose-up" if "up" in command else "exec") or {"exitcode": 0, "stdout": "", "stderr": ""})
    backend._apply_guest_nft = Mock(side_effect=lambda *a, **k: order.append("nft") or IFACE)
    backend.isolation_report = Mock(return_value={"checked": True, "isolated": isolation_ok,
                                                  "evidence": {"deploy_mode": "training"}})
    backend._compose_ps = Mock(return_value={})
    backend._require_healthy_compose = Mock()
    backend._sync_bastion = Mock(side_effect=lambda *a: order.append("bastion"))
    backend._farm_used_access_ips = Mock(return_value=set())
    backend._shutdown_and_destroy_owned = Mock(side_effect=lambda *a, **k: order.append("destroy"))
    return backend, order, written


def leases_in(tmp_path):
    with _placement_lock(str(tmp_path / "r.db")) as db:
        return pve_access.leases(db)


def test_training_up_attaches_access_layer_in_order_and_returns_the_key_once(tmp_path):
    backend, order, written = deploy_backend(tmp_path)
    result = backend.up(SCENARIO, source_compose(), host_id=HOST, deploy_mode="training")

    assert result["ok"] and result["state"] == "running" and result["deploy_mode"] == "training"
    access = result["access"]
    assert access["access_ip"] == IP and access["ssh_port"] == 2222 and access["user"] == "student"
    assert access["private_key"].startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
    description = json.loads(backend.client.configured["description"])
    assert description["deploy_mode"] == "training" and description["access_ip"] == IP
    assert set(backend.client.configured) == {"name", "cores", "memory", "tags", "description"}  # no NIC here
    compose = yaml.safe_load(written["/opt/cr-runtime/docker-compose.yml"])
    assert "cr-jump" in compose["services"] and compose["services"]["web"].get("ports") is None
    assert written[pve_access.JUMP_KEYS_GUEST].startswith("restrict,pty,expiry-time=")
    # NIC/firewall before boot; guest filter before any container; bastion only after isolation passed.
    assert order.index("network") < order.index(f"write:{pve_access.JUMP_KEYS_GUEST}") < order.index("nft") \
        < order.index("compose-up") < order.index("bastion")
    [lease] = leases_in(tmp_path)
    assert lease["ip"] == IP and lease["state"] == "active" and lease["fingerprint"] == access["key_fingerprint"]
    assert "PRIVATE KEY" not in json.dumps(lease)


def test_training_up_with_failed_isolation_tears_down_and_frees_the_never_published_lease(tmp_path):
    backend, order, _ = deploy_backend(tmp_path, isolation_ok=False)
    result = backend.up(SCENARIO, source_compose(), host_id=HOST, deploy_mode="training")
    assert not result["ok"] and "access" not in result
    assert "destroy" in order and "bastion" not in order
    assert result["access_revocation"]["lease_released"] is True and leases_in(tmp_path) == []


def test_training_up_refuses_when_owner_host_setup_is_missing(tmp_path):
    backend, order, _ = deploy_backend(tmp_path)
    backend.training_preflight = Mock(return_value={"ok": False, "errors": ["bastion VM is not verified"]})
    result = backend.up(SCENARIO, source_compose(), host_id=HOST, deploy_mode="training")
    assert result["state"] == "preflight_failed" and not order
    backend._clone_worker.assert_not_called()


def test_training_up_refused_when_disabled(tmp_path):
    backend, _, _ = deploy_backend(tmp_path)
    backend._access = AccessSettings(enabled=False, bridge="vmbr991", subnet="10.99.0.0/24", bastion_ip="10.99.0.2")
    with pytest.raises(ProxmoxBackendError, match="disabled"):
        backend.up(SCENARIO, source_compose(), host_id=HOST, deploy_mode="training")
    backend._clone_worker.assert_not_called()


def test_analysis_up_never_touches_the_access_layer(tmp_path):
    backend, order, written = deploy_backend(tmp_path)
    backend._assert_owned = Mock(return_value={})
    backend.isolation_report = Mock(return_value={"checked": True, "isolated": True, "evidence": {}})
    result = backend.up(SCENARIO, source_compose(), host_id=HOST)
    assert result["ok"] and "access" not in result and "deploy_mode" not in result
    backend.training_preflight.assert_not_called()
    backend._configure_training_network.assert_not_called()
    backend._apply_guest_nft.assert_not_called()
    backend._sync_bastion.assert_not_called()
    assert backend.client.access is None and leases_in(tmp_path) == []
    assert "deploy_mode" not in json.loads(backend.client.configured["description"])
    assert "cr-jump" not in yaml.safe_load(written["/opt/cr-runtime/docker-compose.yml"])["services"]


def test_unknown_deploy_mode_is_rejected(tmp_path):
    backend, _, _ = deploy_backend(tmp_path)
    with pytest.raises(ProxmoxBackendError, match="deploy_mode"):
        backend.up(SCENARIO, source_compose(), host_id=HOST, deploy_mode="open")


def test_down_revokes_at_the_bastion_before_destroying_then_frees_the_address(tmp_path):
    backend, order, _ = deploy_backend(tmp_path)
    up = backend.up(SCENARIO, source_compose(), host_id=HOST, deploy_mode="training")
    assert up["ok"]
    order.clear()
    nonce = json.loads(backend.client.configured["description"])["creation_nonce"]
    backend._assert_owned = Mock(return_value=training_config(description=training_description(creation_nonce=nonce)))
    states = []

    def sync(db, access):
        states.append([lease["state"] for lease in pve_access.leases(db)])
        order.append("bastion")
    backend._sync_bastion = Mock(side_effect=sync)

    result = backend.down(SCENARIO, vmid=VMID, host_id=HOST)
    assert result["ok"] and order.index("bastion") < order.index("destroy")
    assert states[0] == ["revoke_pending"]     # the key is gone from the rendered bastion file first
    assert result["access_revocation"] == {"bastion_synced": True, "lease_released": True}
    assert leases_in(tmp_path) == []


def test_down_keeps_the_address_reserved_when_the_bastion_cannot_be_updated(tmp_path):
    backend, order, _ = deploy_backend(tmp_path)
    assert backend.up(SCENARIO, source_compose(), host_id=HOST, deploy_mode="training")["ok"]
    nonce = json.loads(backend.client.configured["description"])["creation_nonce"]
    backend._assert_owned = Mock(return_value=training_config(description=training_description(creation_nonce=nonce)))
    backend._sync_bastion = Mock(side_effect=ProxmoxBackendError("bastion unreachable"))
    result = backend.down(SCENARIO, vmid=VMID, host_id=HOST)
    assert result["ok"] and "destroy" in order                  # the worker is still torn down
    assert result["access_revocation"]["bastion_synced"] is False
    assert [lease["state"] for lease in leases_in(tmp_path)] == ["revoke_pending"]


class BastionClient:
    """Fake QGA on the bastion: a keys.d directory shared by every instance."""

    def __init__(self, files=None, corrupt=False, chmod_works=True):
        self.files = dict(files or {})
        self.modes = {name: "644" for name in self.files}
        self.corrupt = corrupt
        self.chmod_works = chmod_works
        self.access = None
        self.commands = []
        self._out = {}

    def bastion_write(self, path, *, data, purpose):
        if path.endswith("/file-write"):
            self.files[data["file"]] = data["content"]
            self.modes[data["file"]] = "600"          # qemu-ga creates files 0600 root
            return {"data": None}
        command = data["command"]
        self.commands.append(command)
        if command[0] == "/usr/bin/chmod":
            if self.chmod_works:
                self.modes[command[2]] = command[1].lstrip("0")
            out = ""
        elif command[0] == "/usr/bin/mv":
            self.files[command[3]] = self.files.pop(command[2])
            self.modes[command[3]] = self.modes.pop(command[2])
            out = ""
        elif command[0] == "/usr/bin/stat":
            out = f"{self.modes[command[-1]]} root:root\n"
        elif command[0] == "/usr/bin/sha256sum":
            body = self.files[command[1]] + ("tampered" if self.corrupt else "")
            out = f"{hashlib.sha256(body.encode()).hexdigest()}  {command[1]}\n"
        else:
            out = "".join(content for name, content in sorted(self.files.items()) if name.endswith(".keys"))
        self._out[len(self._out) + 1] = out
        return {"data": {"pid": len(self._out)}}

    def request(self, method, path, params=None, **kwargs):
        return {"data": {"exited": 1, "exitcode": 0, "out-data": self._out[params["pid"]]}}


def sync_with(db_path, client):
    backend = ProxmoxBackend(settings_for(db_path), client=client, access=ACCESS)
    with _placement_lock(str(db_path)) as db:
        backend._sync_bastion(db, ACCESS)
        owner = pve_access.instance_owner(db)
        return backend, owner, pve_access.leases(db)


def test_sync_bastion_rewrites_only_this_instances_file_confirms_it_and_drops_orphans(tmp_path):
    db_path = tmp_path / "r.db"
    reserve_with_lease(db_path)
    with _placement_lock(str(db_path)) as db:     # an orphan lease whose worker was reaped elsewhere
        db.execute("INSERT INTO pve_access_leases VALUES(?,?,?,?,?,?,?,?,?)",
                   (900150, "10.99.0.11", "gone", HOST, PUBKEY, "SHA256:y", "2099-01-01T00:00:00+00:00",
                    "active", "now"))
        db.commit()
    other = pve_access.bastion_keys_file("b" * 32)
    other_line = f'restrict,port-forwarding,permitopen="10.99.0.40:2222" {PUBKEY} cr-lease-900170\n'
    client = BastionClient({other: other_line})
    _, owner, remaining = sync_with(db_path, client)
    mine = client.files[pve_access.bastion_keys_file(owner)]
    assert f'permitopen="{IP}:2222"' in mine and "10.99.0.11" not in mine
    assert client.files[other] == other_line                       # never touches another instance's file
    assert client.commands[:2] == pve_access.bastion_install_commands(owner)   # chmod 0644 BEFORE rename
    assert [command[0] for command in client.commands] == [
        "/usr/bin/chmod", "/usr/bin/mv", "/usr/bin/sha256sum", "/usr/bin/stat", "/usr/local/sbin/cr-bastion-keys"]
    assert client.modes[pve_access.bastion_keys_file(owner)] == "644"
    assert [lease["vmid"] for lease in remaining] == [VMID]        # orphan released only after confirmation


def test_sync_bastion_keeps_the_address_when_the_readback_does_not_match(tmp_path):
    db_path = tmp_path / "r.db"
    reserve_with_lease(db_path)
    with _placement_lock(str(db_path)) as db:
        db.execute("INSERT INTO pve_access_leases VALUES(?,?,?,?,?,?,?,?,?)",
                   (900150, "10.99.0.11", "gone", HOST, PUBKEY, "SHA256:y", "2099-01-01T00:00:00+00:00",
                    "revoke_pending", "now"))
        db.commit()
    with pytest.raises(ProxmoxBackendError, match="readback"):
        sync_with(db_path, BastionClient(corrupt=True))
    assert sorted(lease["vmid"] for lease in leases_in(tmp_path)) == [VMID, 900150]


def test_sync_bastion_fails_closed_when_sshd_could_not_read_the_key_file(tmp_path):
    """R2-1: a 0600 key file would make every student login fail while deploy reports success."""
    db_path = tmp_path / "r.db"
    reserve_with_lease(db_path)
    with pytest.raises(ProxmoxBackendError, match="0644"):
        sync_with(db_path, BastionClient(chmod_works=False))


def test_address_still_keyed_by_any_instance_is_not_released(tmp_path):
    db_path = tmp_path / "r.db"
    reserve_with_lease(db_path)
    with _placement_lock(str(db_path)) as db:
        db.execute("INSERT INTO pve_access_leases VALUES(?,?,?,?,?,?,?,?,?)",
                   (900150, "10.99.0.11", "gone", HOST, PUBKEY, "SHA256:y", "2099-01-01T00:00:00+00:00",
                    "revoke_pending", "now"))
        db.commit()
    stale = {pve_access.bastion_keys_file("c" * 32):
             f'restrict,port-forwarding,permitopen="10.99.0.11:2222" {PUBKEY} cr-lease-900150\n'}
    _, _, remaining = sync_with(db_path, BastionClient(stale))
    assert sorted(lease["vmid"] for lease in remaining) == [VMID, 900150]


def test_farm_evidence_excludes_live_worker_addresses_and_any_keyed_address(tmp_path):
    client = BastionClient({pve_access.bastion_keys_file("c" * 32):
                            f'restrict,port-forwarding,permitopen="10.99.0.20:2222" {PUBKEY} x\n'})
    other_worker = training_config(description=training_description(access_ip="10.99.0.21"),
                                   ipconfig0="ip=10.99.0.22/24")
    configs = {900160: other_worker}

    def request(method, path, params=None, **kwargs):
        if path in {"/api2/json/nodes/pve4-bbf/qemu/900002/agent/exec-status"}:
            return BastionClient.request(client, method, path, params=params)
        if path == "/api2/json/pools/cr-range":
            return {"data": {"members": [{"vmid": 900000}, {"vmid": 900002}, {"vmid": 900160}]}}
        return {"data": configs[int(path.split("/")[-2])]}
    client.request = request
    backend = ProxmoxBackend(settings_for(tmp_path / "r.db"), client=client, access=ACCESS)
    used = backend._farm_used_access_ips(ACCESS)
    assert used == {"10.99.0.20", "10.99.0.21", "10.99.0.22"}
    key = pve_access.StudentKey("x", PUBKEY, "SHA256:a")
    with _placement_lock(str(tmp_path / "r.db")) as db:
        lease = pve_access.allocate_lease(db, ACCESS, vmid=VMID, scenario_id=SCENARIO, host_id=HOST, key=key,
                                          farm_used=used | {"10.99.0.3"})
    assert lease["ip"] == "10.99.0.4"


def test_registry_rows_are_pruned_only_once_the_bastion_no_longer_keys_them(tmp_path):
    key = pve_access.StudentKey("x", PUBKEY, "SHA256:a")
    with _placement_lock(str(tmp_path / "r.db")) as db:
        lease = pve_access.allocate_lease(db, ACCESS, vmid=VMID, scenario_id=SCENARIO, host_id=HOST, key=key)
        db.execute("DELETE FROM pve_access_leases")   # crash window: registry row without a local lease
        db.commit(); db.execute("BEGIN EXCLUSIVE")
        pve_access.prune_registry(db, ACCESS, confirmed_absent=set())
        assert lease["ip"] in pve_access.registry_ips(ACCESS)
        pve_access.prune_registry(db, ACCESS, confirmed_absent={lease["ip"]})
        assert lease["ip"] not in pve_access.registry_ips(ACCESS)


def test_delete_lease_refuses_an_active_lease_and_frees_the_registry_only_after_revoke(tmp_path):
    key = pve_access.StudentKey("x", PUBKEY, "SHA256:a")
    with _placement_lock(str(tmp_path / "r.db")) as db:
        lease = pve_access.allocate_lease(db, ACCESS, vmid=VMID, scenario_id=SCENARIO, host_id=HOST, key=key)
        pve_access.delete_lease(db, VMID, ACCESS)                 # active: no-op
        assert pve_access.lease_for(db, VMID) and lease["ip"] in pve_access.registry_ips(ACCESS)
        pve_access.mark_revoke_pending(db, VMID)
        pve_access.delete_lease(db, VMID, ACCESS)
        assert pve_access.lease_for(db, VMID) is None and pve_access.registry_ips(ACCESS) == {}


def test_training_vmid_choice_skips_vmids_that_still_hold_a_lease(tmp_path):
    backend, _, _ = deploy_backend(tmp_path)
    with _placement_lock(str(tmp_path / "r.db")) as db:
        pve_access.ensure_schema(db)
        db.execute("INSERT INTO pve_access_leases VALUES(?,?,?,?,?,?,?,?,?)",
                   (VMID, IP, "old", HOST, PUBKEY, "SHA256:old", "2099-01-01T00:00:00+00:00", "revoke_pending", "n"))
        db.commit()
    backend._next_vmid = Mock(return_value=VMID + 1)
    result = backend.up(SCENARIO, source_compose(), host_id=HOST, deploy_mode="training")
    assert backend._next_vmid.call_args.kwargs == {"exclude": {VMID}}
    assert result["ok"] and result["vmid"] == VMID + 1 and result["access"]["access_ip"] != IP


def test_manager_never_records_the_private_key(monkeypatch):
    from app.deploy import manager

    recorded = []
    backend = Mock()
    backend.up.return_value = {"ok": True, "state": "running", "vmid": VMID, "deploy_mode": "training",
                               "access": {"access_ip": IP, "private_key": "-----BEGIN OPENSSH PRIVATE KEY-----x"}}
    monkeypatch.setattr(manager, "inventory_plan_blockers", lambda *_: [])
    monkeypatch.setattr(manager.store, "get", lambda *_: {})
    monkeypatch.setattr(manager, "deploy_backend", lambda: "proxmox")
    monkeypatch.setattr(manager, "_backend_conflict", lambda *_: None)
    monkeypatch.setattr(manager, "get_generated", lambda *_: {"compose": source_compose()})
    monkeypatch.setattr(manager, "_active_proxmox_deployment", lambda *_: None)
    monkeypatch.setattr(manager, "_proxmox_backend", lambda: backend)
    monkeypatch.setattr(manager, "_proxmox_isolation_report",
                        lambda *a, **k: {"checked": True, "isolated": True, "evidence": {"x": 1}})
    monkeypatch.setattr(manager, "record", lambda sid, action, state, details: recorded.append(details) or {})
    monkeypatch.setenv("CR_PVE_ACCESS_BASTION_HOST", "bastion.lab.example")

    response = manager.do_up(SCENARIO, deploy_mode="training")
    assert backend.up.call_args.kwargs["deploy_mode"] == "training"
    assert response["access"]["private_key"].startswith("-----BEGIN")
    assert "ProxyJump cr@bastion.lab.example" in response["access"]["ssh_config"]
    assert "PRIVATE KEY" not in json.dumps(recorded)

    backend.up.reset_mock()
    manager.do_up(SCENARIO)
    assert "deploy_mode" not in backend.up.call_args.kwargs     # analysis call is the unchanged one


def test_analysis_preflight_can_read_but_never_write_the_bastion_pool_member():
    client = guard_client()
    for path in ("/api2/json/nodes/pve4-bbf/qemu/900002/config",
                 "/api2/json/nodes/pve4-bbf/qemu/900002/status/current"):
        client._guard("GET", path, {}, {})
    client._owner_proof = 900002
    client._config_proof = 900002
    for method, path, data in (("POST", "/api2/json/nodes/pve4-bbf/qemu/900002/status/start", {}),
                               ("PUT", "/api2/json/nodes/pve4-bbf/qemu/900002/config", {"name": "x"}),
                               ("DELETE", "/api2/json/nodes/pve4-bbf/qemu/900002", {}),
                               ("POST", f"{BASTION}/exec", {"command": list(pve_access.BASTION_KEYS_COMMAND)})):
        with pytest.raises(PveError):
            client._guard(method, path, {}, data)


@pytest.mark.parametrize("row, ok", [
    ({"iface": "vmbr991", "type": "bridge", "bridge_ports": ""}, True),
    ({"iface": "vmbr991", "type": "bridge"}, False),                                  # unknown ports
    ({"iface": "vmbr991", "type": "bridge", "bridge_ports": "nic1"}, False),          # uplink
    ({"iface": "vmbr991", "type": "bridge", "bridge_ports": "", "cidr": "10.99.0.1/24"}, False),
    ({"iface": "vmbr991", "type": "bridge", "bridge_ports": "", "bridge_vlan_aware": 1}, False),
    ({"iface": "vmbr990", "type": "bridge", "bridge_ports": ""}, False),               # access bridge absent
])
def test_access_bridge_must_exist_without_uplink_or_host_address(tmp_path, row, ok):
    client = Mock()
    client.request.return_value = {"data": [row]}
    backend = ProxmoxBackend(settings_for(tmp_path / "r.db"), client=client, access=ACCESS)
    assert backend._access_bridge_report(ACCESS)["ok"] is ok


@pytest.mark.parametrize("sysctls", [
    {"net.ipv4.ip_forward": "0", "net.ipv4.conf.all.forwarding": "1"},
    {"net.ipv4.ip_forward": "0", "net.ipv6.conf.all.forwarding": "1"},
    {"net.ipv4.conf.all.forwarding": "1"},
    {},
    ["net.ipv4.ip_forward=0", "net.ipv4.conf.default.forwarding=1"],
])
def test_jump_sysctls_must_be_exactly_ip_forward_off(sysctls):
    """R2-2: any extra (forwarding-enabling) sysctl fails the declaration AND the runtime readback."""
    assert pve_access.compose_errors(guest_compose_config(jump_extra={"sysctls": sysctls}), SCENARIO, IP)
    assert pve_access.jump_hostconfig_errors({**JUMP_HOSTCONFIG, "Sysctls": sysctls}, IP)
    assert pve_access.compose_errors(guest_compose_config(), SCENARIO, IP) == []
    assert pve_access.jump_hostconfig_errors(JUMP_HOSTCONFIG, IP) == []
