"""Training-mode access layer for PVE workers (student SSH).

This is the only code that lets a worker VM have a network interface. It is used only when a
caller explicitly asks for ``deploy_mode="training"`` *and* ``CR_PVE_TRAINING_ENABLED=true``.
The default zero-NIC "analysis" mode never calls anything here.

Topology (one training worker):

    student --ssh--> bastion VM (BASTION_VMID; LAN leg + access leg)
                       | only `permitopen=<worker access IP>:2222`, no shell
                       v
    access bridge (settings.bridge; no uplink, no host address; PVE firewall per NIC)
                       |
    worker VM net0 (static IP, no default route; guest nftables cr_access table)
                       | DNAT <ip>:2222 -> cr-jump:22 only
                       v
    cr-jump container (sshd; student key; no capabilities to change networking)
                       | the scenario attacker's internal lab networks only
                       v
    target containers (internal: true + gateway_mode_ipv4: isolated, no ports) -- unchanged
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import sqlite3
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

import yaml

ACCESS_SSH_PORT = 2222
JUMP_SERVICE = "cr-jump"
ACCESS_NETWORK = "cr-access"
ACCESS_DOCKER_BRIDGE = "cr-acc0"
JUMP_USER = "student"
# Approved farm design §4.5: the single bastion VM lives in our template sub-range.
BASTION_VMID = 900002
BASTION_KEYS_PATH = "/etc/cr-bastion/authorized_keys"
BASTION_KEYS_STAGING = "/etc/cr-bastion/authorized_keys.new"
JUMP_KEYS_GUEST = "/opt/cr-runtime/access/authorized_keys"
NFT_GUEST = "/opt/cr-runtime/access/cr-access.nft"
TRAINING_GUEST_FILES = frozenset({JUMP_KEYS_GUEST, NFT_GUEST})
ANALYSIS_BRIDGE = "vmbr990"
MASQ_OPT = "com.docker.network.bridge.enable_ip_masquerade"
BRIDGE_NAME_OPT = "com.docker.network.bridge.name"
ISOLATED_OPT = "com.docker.network.bridge.gateway_mode_ipv4"
NFT_TABLE = "cr_access"
FIREWALL_OPTIONS = {"enable": 1, "policy_in": "DROP", "policy_out": "DROP", "ipfilter": 1,
                    "macfilter": 1, "dhcp": 0, "ndp": 0, "radv": 0}
IPFILTER_SET = "ipfilter-net0"
_BRIDGE_RE = re.compile(r"^vmbr\d{1,4}$")
_IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}(?::[A-Za-z0-9._-]{1,64})?(?:@sha256:[a-f0-9]{64})?$")
_PUBKEY_RE = re.compile(r"^ssh-ed25519 [A-Za-z0-9+/]{68}$")
_IFACE_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,15}$")


class AccessError(RuntimeError):
    pass


@dataclass(frozen=True)
class AccessSettings:
    enabled: bool
    bridge: str
    subnet: str
    bastion_ip: str
    jump_image: str = "cr-jump:1"
    key_ttl_hours: int = 8
    attacker_service: str = "attacker"

    @classmethod
    def from_env(cls) -> "AccessSettings":
        return cls(enabled=os.getenv("CR_PVE_TRAINING_ENABLED", "").lower() == "true",
                   bridge=os.getenv("CR_PVE_ACCESS_BRIDGE", ""),
                   subnet=os.getenv("CR_PVE_ACCESS_SUBNET", ""),
                   bastion_ip=os.getenv("CR_PVE_ACCESS_BASTION_IP", ""),
                   jump_image=os.getenv("CR_PVE_ACCESS_JUMP_IMAGE", "cr-jump:1"),
                   key_ttl_hours=int(os.getenv("CR_PVE_ACCESS_KEY_TTL_HOURS", "8")),
                   attacker_service=os.getenv("CR_PVE_ACCESS_ATTACKER_SERVICE", "attacker"))

    @property
    def network(self) -> ipaddress.IPv4Network:
        return ipaddress.IPv4Network(self.subnet, strict=True)

    def validate(self) -> None:
        """Fail closed: training mode needs every access parameter explicitly and sanely set."""
        if not self.enabled:
            raise AccessError("training deploy mode is disabled (CR_PVE_TRAINING_ENABLED is not true)")
        if not _BRIDGE_RE.fullmatch(self.bridge or "") or self.bridge in {"vmbr0", ANALYSIS_BRIDGE}:
            # The analysis bridge must keep "no VM NIC is ever attached" as a simple invariant.
            raise AccessError("CR_PVE_ACCESS_BRIDGE must be a dedicated vmbrN bridge, not vmbr0 or vmbr990")
        try:
            network = self.network
            bastion = ipaddress.IPv4Address(self.bastion_ip)
        except ValueError:
            raise AccessError("CR_PVE_ACCESS_SUBNET / CR_PVE_ACCESS_BASTION_IP are not valid IPv4 values") from None
        if not network.is_private or not 16 <= network.prefixlen <= 29:
            raise AccessError("access subnet must be a private IPv4 network between /16 and /29")
        if bastion not in network or bastion in {network.network_address, network.broadcast_address}:
            raise AccessError("bastion IP must be a host address inside the access subnet")
        if not _IMAGE_RE.fullmatch(self.jump_image or ""):
            raise AccessError("CR_PVE_ACCESS_JUMP_IMAGE is not a valid local image reference")
        if not 1 <= self.key_ttl_hours <= 72:
            raise AccessError("CR_PVE_ACCESS_KEY_TTL_HOURS must be 1-72")
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", self.attacker_service or ""):
            raise AccessError("CR_PVE_ACCESS_ATTACKER_SERVICE is invalid")

    def pool(self) -> list[str]:
        """Worker addresses: every host except .1 (reserved) and the bastion."""
        network = self.network
        reserved = {network.network_address + 1, ipaddress.IPv4Address(self.bastion_ip)}
        return [str(ip) for ip in network.hosts() if ip not in reserved]


# --------------------------------------------------------------------------- keys

@dataclass(frozen=True)
class StudentKey:
    private_key: str          # OpenSSH private key; returned once, never persisted server-side
    public_key: str           # "ssh-ed25519 AAAA..." (no comment)
    fingerprint: str          # SHA256:... as printed by ssh-keygen


def generate_student_key(comment: str) -> StudentKey:
    """Ephemeral ed25519 keypair. The private key only lives in memory and in the API response."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", comment):
        raise AccessError("invalid key comment")
    with tempfile.TemporaryDirectory(prefix="cr-key-") as directory:
        os.chmod(directory, 0o700)
        path = Path(directory) / "id_ed25519"
        try:
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(path)],
                           check=True, capture_output=True, timeout=30)
            fingerprint = subprocess.run(["ssh-keygen", "-l", "-E", "sha256", "-f", str(path) + ".pub"],
                                         check=True, capture_output=True, text=True, timeout=30).stdout.split()[1]
        except (OSError, subprocess.SubprocessError, IndexError):
            raise AccessError("could not generate a student SSH key") from None
        private_key = path.read_text(encoding="utf-8")
        public_key = " ".join(path.with_suffix(".pub").read_text(encoding="utf-8").split()[:2])
    if not _PUBKEY_RE.fullmatch(public_key) or not fingerprint.startswith("SHA256:"):
        raise AccessError("generated SSH key has an unexpected format")
    return StudentKey(private_key=private_key, public_key=public_key, fingerprint=fingerprint)


def _expiry(expires_at: str) -> str:
    return datetime.fromisoformat(expires_at).astimezone(timezone.utc).strftime("%Y%m%d%H%M") + "Z"


def render_jump_authorized_keys(public_key: str, expires_at: str, vmid: int) -> str:
    """The jump box accepts only this lab's key: interactive shell, no forwarding of any kind."""
    if not _PUBKEY_RE.fullmatch(public_key):
        raise AccessError("invalid student public key")
    return f'restrict,pty,expiry-time="{_expiry(expires_at)}" {public_key} cr-lease-{int(vmid)}\n'


def render_bastion_authorized_keys(leases: list[Mapping[str, Any]]) -> str:
    """One line per active lease; each key may only open a TCP channel to its own jump box."""
    lines = ["# managed by CyberRange; rewritten in full on every change\n"]
    for lease in sorted(leases, key=lambda item: int(item["vmid"])):
        if lease.get("state") != "active":
            continue
        ip = str(ipaddress.IPv4Address(lease["ip"]))
        if not _PUBKEY_RE.fullmatch(str(lease["public_key"])):
            raise AccessError("lease has an invalid public key")
        lines.append(f'restrict,port-forwarding,permitopen="{ip}:{ACCESS_SSH_PORT}",'
                     f'expiry-time="{_expiry(lease["expires_at"])}" {lease["public_key"]} '
                     f'cr-lease-{int(lease["vmid"])}\n')
    return "".join(lines)


def client_ssh_config(*, bastion_host: str, access_ip: str, vmid: int) -> str:
    """What the student pastes into ~/.ssh/config (bastion_host is the LAN name the owner publishes)."""
    return (f"Host cr-lab-{int(vmid)}\n"
            f"  HostName {ipaddress.IPv4Address(access_ip)}\n"
            f"  Port {ACCESS_SSH_PORT}\n  User {JUMP_USER}\n"
            f"  IdentityFile ~/.ssh/cr-lab-{int(vmid)}\n  IdentitiesOnly yes\n"
            f"  ProxyJump cr@{bastion_host}\n")


# --------------------------------------------------------------------------- IP leases

def ensure_schema(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS pve_access_leases ("
        "vmid INTEGER PRIMARY KEY CHECK(vmid BETWEEN 900100 AND 900999), "
        "ip TEXT NOT NULL UNIQUE, scenario_id TEXT NOT NULL, host_id TEXT NOT NULL, "
        "public_key TEXT NOT NULL, fingerprint TEXT NOT NULL, expires_at TEXT NOT NULL, "
        "state TEXT NOT NULL CHECK(state IN ('active','revoke_pending')), updated_at TEXT NOT NULL)")


def has_schema(connection: sqlite3.Connection) -> bool:
    return connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='pve_access_leases'").fetchone() is not None


def _commit(connection: sqlite3.Connection) -> None:
    connection.commit()
    connection.execute("BEGIN EXCLUSIVE")


def leases(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    if not has_schema(connection):
        return []
    rows = connection.execute("SELECT vmid, ip, scenario_id, host_id, public_key, fingerprint, "
                              "expires_at, state FROM pve_access_leases ORDER BY vmid").fetchall()
    keys = ("vmid", "ip", "scenario_id", "host_id", "public_key", "fingerprint", "expires_at", "state")
    return [dict(zip(keys, row)) for row in rows]


def lease_for(connection: sqlite3.Connection, vmid: int) -> dict[str, Any] | None:
    return next((lease for lease in leases(connection) if lease["vmid"] == vmid), None)


def allocate_lease(connection: sqlite3.Connection, settings: AccessSettings, *, vmid: int,
                   scenario_id: str, host_id: str, key: StudentKey) -> dict[str, Any]:
    """Durably reserve one access IP. revoke_pending rows keep their IP until the bastion forgets them."""
    ensure_schema(connection)
    if lease_for(connection, vmid) is not None:
        raise AccessError("worker VMID already holds an access lease; reconcile before reuse")
    used = {lease["ip"] for lease in leases(connection)}
    free = [ip for ip in settings.pool() if ip not in used]
    if not free:
        raise AccessError("access IP pool is exhausted")
    now = datetime.now(timezone.utc)
    lease = {"vmid": vmid, "ip": free[0], "scenario_id": scenario_id, "host_id": host_id,
             "public_key": key.public_key, "fingerprint": key.fingerprint,
             "expires_at": (now + timedelta(hours=settings.key_ttl_hours)).replace(microsecond=0).isoformat(),
             "state": "active"}
    connection.execute("INSERT INTO pve_access_leases(vmid, ip, scenario_id, host_id, public_key, "
                       "fingerprint, expires_at, state, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                       (vmid, lease["ip"], scenario_id, host_id, key.public_key, key.fingerprint,
                        lease["expires_at"], "active", now.isoformat()))
    _commit(connection)
    return lease


def mark_revoke_pending(connection: sqlite3.Connection, vmid: int) -> None:
    connection.execute("UPDATE pve_access_leases SET state='revoke_pending', updated_at=? WHERE vmid=?",
                       (datetime.now(timezone.utc).isoformat(), vmid))
    _commit(connection)


def delete_lease(connection: sqlite3.Connection, vmid: int) -> None:
    connection.execute("DELETE FROM pve_access_leases WHERE vmid=? AND state='revoke_pending'", (vmid,))
    _commit(connection)


# --------------------------------------------------------------------------- PVE config values

def net0_value(settings: AccessSettings) -> str:
    """Exactly one virtio NIC on the access bridge with the PVE firewall hook enabled. PVE adds the MAC."""
    return f"virtio,bridge={settings.bridge},firewall=1"


def ipconfig0_value(settings: AccessSettings, ip: str) -> str:
    """Static address and deliberately NO gateway: the guest gets no default route."""
    return f"ip={ipaddress.IPv4Address(ip)}/{settings.network.prefixlen}"


def firewall_rule(settings: AccessSettings) -> dict[str, Any]:
    return {"type": "in", "action": "ACCEPT", "proto": "tcp", "dport": str(ACCESS_SSH_PORT),
            "source": str(ipaddress.IPv4Address(settings.bastion_ip)), "iface": "net0", "enable": 1}


def parse_net(value: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for index, part in enumerate(str(value).split(",")):
        key, sep, item = part.partition("=")
        if index == 0 and sep and key in {"virtio", "e1000", "e1000e", "rtl8139", "vmxnet3"}:
            fields["model"], fields["macaddr"] = key, item
            continue
        fields[key] = item if sep else ""
    return fields


def training_nic_errors(config: Mapping[str, Any], settings: AccessSettings, ip: str) -> list[str]:
    """Static PVE-config proof of the training topology: one NIC, right bridge, firewall on, no gateway."""
    errors: list[str] = []
    nics = {key: value for key, value in config.items() if re.fullmatch(r"net\d+", str(key)) and value}
    if set(nics) != {"net0"}:
        errors.append(f"training worker must have exactly one NIC (net0); found {sorted(nics) or 'none'}")
        return errors
    net = parse_net(str(nics["net0"]))
    allowed_keys = {"model", "macaddr", "bridge", "firewall"}
    if net.get("model") != "virtio" or net.get("bridge") != settings.bridge or net.get("firewall") != "1":
        errors.append("net0 must be virtio on the access bridge with firewall=1")
    if not re.fullmatch(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}", net.get("macaddr", "")):
        errors.append("net0 has no valid MAC address")
    if set(net) - allowed_keys:
        errors.append(f"net0 carries unexpected options: {sorted(set(net) - allowed_keys)}")
    ipconfigs = {key: value for key, value in config.items() if re.fullmatch(r"ipconfig\d+", str(key)) and value}
    if ipconfigs != {"ipconfig0": ipconfig0_value(settings, ip)}:
        errors.append("cloud-init ipconfig must be exactly the leased static address with no gateway")
    return errors


def firewall_errors(options: Any, rules: Any, ipset: Any, settings: AccessSettings, ip: str) -> list[str]:
    """Hypervisor-level filter on net0 (outside the guest, so guest root cannot change it)."""
    errors: list[str] = []
    if not isinstance(options, Mapping):
        return ["VM firewall options are unreadable"]
    for key, expected in FIREWALL_OPTIONS.items():
        if str(options.get(key, "")) != str(expected):
            errors.append(f"VM firewall option {key} is not {expected}")
    expected_rule = firewall_rule(settings)
    observed = [rule for rule in rules if isinstance(rule, Mapping)] if isinstance(rules, list) else None
    if observed is None or len(observed) != 1 or any(
            str(observed[0].get(key, "")) != str(value) for key, value in expected_rule.items()):
        errors.append("VM firewall must hold exactly one rule: IN ACCEPT tcp/2222 from the bastion on net0")
    cidrs = sorted(str(entry.get("cidr", "")) for entry in ipset if isinstance(entry, Mapping)) \
        if isinstance(ipset, list) else None
    if cidrs not in ([ip], [f"{ip}/32"]):
        errors.append("VM ipfilter-net0 must contain only the leased address")
    return errors


# --------------------------------------------------------------------------- guest Compose + nftables

def training_compose(parsed: Mapping[str, Any], scenario_id: str, settings: AccessSettings,
                     ip: str) -> tuple[str, dict[str, Any]]:
    """Add the single jump service and its access network to an already-normalized lab Compose.

    Everything the analysis normalizer produced is kept as is: every scenario network stays
    internal + isolated, and no scenario service has ports. Only `cr-jump` gets the access network.
    """
    document = json.loads(json.dumps(parsed))
    services: dict[str, Any] = document["services"]
    networks: dict[str, Any] = document["networks"]
    if JUMP_SERVICE in services or ACCESS_NETWORK in networks:
        raise AccessError(f"scenario may not define the reserved {JUMP_SERVICE} service or {ACCESS_NETWORK} network")
    attacker = services.get(settings.attacker_service)
    if not isinstance(attacker, dict):
        raise AccessError(f"training mode needs the scenario attacker service '{settings.attacker_service}'")
    attachments = attacker.get("networks")
    vantage = sorted(attachments if isinstance(attachments, list) else (attachments or {}))
    if not vantage or not set(vantage) <= set(networks):
        raise AccessError("scenario attacker service has no internal lab network to join")
    for name, service in services.items():
        if service.get("ports") or service.get("network_mode"):
            raise AccessError(f"scenario service {name} must not publish ports in training mode")
    for name, network in networks.items():
        if network.get("internal") is not True or (network.get("driver_opts") or {}).get(ISOLATED_OPT) != "isolated":
            raise AccessError(f"scenario network {name} is not internal + isolated")
    ip = str(ipaddress.IPv4Address(ip))
    networks[ACCESS_NETWORK] = {"name": access_network_name(scenario_id), "driver": "bridge", "internal": False,
                                "driver_opts": {MASQ_OPT: "false", BRIDGE_NAME_OPT: ACCESS_DOCKER_BRIDGE}}
    services[JUMP_SERVICE] = {
        "image": settings.jump_image, "pull_policy": "never", "restart": "unless-stopped",
        "container_name": f"cr-demo-{scenario_id}-{JUMP_SERVICE}",
        "hostname": "jump", "networks": [ACCESS_NETWORK, *vantage],
        "ports": [f"{ip}:{ACCESS_SSH_PORT}:22/tcp"],
        "volumes": [f"{JUMP_KEYS_GUEST}:/etc/cr-jump/authorized_keys:ro"],
        # sshd needs to switch to the student user and chroot its privsep child; nothing that
        # could change routes, interfaces, or raw sockets (no NET_ADMIN / NET_RAW / SYS_ADMIN).
        "cap_drop": ["ALL"], "cap_add": ["CHOWN", "SETUID", "SETGID", "SYS_CHROOT", "AUDIT_WRITE", "NET_BIND_SERVICE"],
        "security_opt": ["no-new-privileges:true"],
        "sysctls": {"net.ipv4.ip_forward": "0"},
        "pids_limit": 256, "mem_limit": "512m", "cpus": 1.0,
        "healthcheck": {"test": ["CMD", "/usr/sbin/sshd", "-t"], "interval": "10s", "timeout": "5s", "retries": 6},
    }
    rendered = yaml.safe_dump(document, sort_keys=False, allow_unicode=True)
    return rendered, document


def access_network_name(scenario_id: str) -> str:
    return f"cr-demo-{scenario_id}-{ACCESS_NETWORK}"


def render_guest_nft(iface: str, ip: str) -> str:
    """Guest-side second layer. Applied atomically with `nft -f`; base chains here drop regardless
    of Docker's own accept rules (a drop in any base chain on a hook is final).

    - Nothing on the access NIC reaches the VM itself (its own sshd/QGA-free services stay dark).
    - From the access NIC, only DNAT'ed tcp/2222->cr-jump:22 is forwarded, only to the jump bridge.
    - Nothing initiates outward on the access NIC (replies only): no egress, no cross-student traffic.
    - The jump container cannot open anything on the VM itself.
    """
    if not _IFACE_RE.fullmatch(iface) or iface in {"lo", ACCESS_DOCKER_BRIDGE}:
        raise AccessError("invalid guest access interface name")
    ip = str(ipaddress.IPv4Address(ip))
    return (
        f"table inet {NFT_TABLE}\n"
        f"delete table inet {NFT_TABLE}\n"
        f"table inet {NFT_TABLE} {{\n"
        f"  chain input {{ type filter hook input priority -10; policy accept;\n"
        f"    iifname {{ \"{iface}\", \"{ACCESS_DOCKER_BRIDGE}\" }} ct state established,related accept\n"
        f"    iifname {{ \"{iface}\", \"{ACCESS_DOCKER_BRIDGE}\" }} drop\n  }}\n"
        f"  chain forward {{ type filter hook forward priority -10; policy accept;\n"
        f"    iifname \"{iface}\" oifname \"{ACCESS_DOCKER_BRIDGE}\" tcp dport 22 ct status dnat "
        f"ct original ip daddr {ip} ct original proto-dst {ACCESS_SSH_PORT} accept\n"
        f"    iifname \"{iface}\" drop\n"
        f"    oifname \"{iface}\" ct state established,related accept\n"
        f"    oifname \"{iface}\" drop\n  }}\n"
        f"  chain output {{ type filter hook output priority -10; policy accept;\n"
        f"    oifname \"{iface}\" ct state established,related accept\n"
        f"    oifname \"{iface}\" drop\n  }}\n"
        f"}}\n")


def nft_errors(ruleset_json: str, iface: str) -> list[str]:
    """Read back `nft -j list table inet cr_access`: three base chains hooked at the expected points."""
    try:
        items = json.loads(ruleset_json).get("nftables", [])
    except (TypeError, ValueError, AttributeError):
        return ["guest access nftables table is unreadable"]
    chains = {item["chain"]["name"]: item["chain"] for item in items
              if isinstance(item, dict) and isinstance(item.get("chain"), dict)
              and item["chain"].get("table") == NFT_TABLE}
    errors = []
    for name in ("input", "forward", "output"):
        chain = chains.get(name)
        if not chain or chain.get("hook") != name or chain.get("type") != "filter":
            errors.append(f"guest access nftables chain {name} is missing")
    drops = [item["rule"] for item in items if isinstance(item, dict) and isinstance(item.get("rule"), dict)
             and any("drop" in expr for expr in item["rule"].get("expr", []) if isinstance(expr, dict))]
    text = json.dumps(drops)
    if len(drops) < 4 or f'"{iface}"' not in text:
        errors.append("guest access nftables drop rules for the access interface are missing")
    return errors


def compose_errors(compose_document: Mapping[str, Any], scenario_id: str, ip: str) -> list[str]:
    """Guest `docker compose config` proof: only cr-jump touches the access network or publishes a port."""
    errors: list[str] = []
    services = compose_document.get("services") if isinstance(compose_document, Mapping) else None
    networks = compose_document.get("networks") if isinstance(compose_document, Mapping) else None
    if not isinstance(services, Mapping) or not isinstance(networks, Mapping):
        return ["guest Compose configuration is unreadable"]
    access = networks.get(ACCESS_NETWORK)
    if not isinstance(access, Mapping):
        return ["access network is missing from the guest Compose configuration"]
    if (access.get("internal") is True or access.get("driver") not in (None, "bridge")
            or (access.get("driver_opts") or {}) != {MASQ_OPT: "false", BRIDGE_NAME_OPT: ACCESS_DOCKER_BRIDGE}):
        errors.append("access network must be a non-masquerading bridge named cr-acc0")
    for name, service in services.items():
        attached = service.get("networks") if isinstance(service, Mapping) else None
        attached = set(attached if isinstance(attached, (list, dict)) else [])
        ports = service.get("ports") if isinstance(service, Mapping) else None
        if name == JUMP_SERVICE:
            if ACCESS_NETWORK not in attached:
                errors.append("cr-jump is not attached to the access network")
            published = [(str(p.get("host_ip")), str(p.get("published")), int(p.get("target", 0)),
                          p.get("protocol", "tcp")) for p in ports or [] if isinstance(p, Mapping)]
            if published != [(ip, str(ACCESS_SSH_PORT), 22, "tcp")]:
                errors.append("cr-jump must publish exactly <access IP>:2222 -> 22/tcp")
            caps = set(service.get("cap_add") or [])
            if "ALL" not in set(service.get("cap_drop") or []) or caps & {"NET_ADMIN", "NET_RAW", "SYS_ADMIN"}:
                errors.append("cr-jump must drop all capabilities and never hold NET_ADMIN/NET_RAW/SYS_ADMIN")
            if service.get("privileged"):
                errors.append("cr-jump must not be privileged")
            continue
        if ACCESS_NETWORK in attached:
            errors.append(f"target service {name} is attached to the access network")
        if ports:
            errors.append(f"target service {name} publishes a port")
        if service.get("network_mode") or service.get("privileged"):
            errors.append(f"target service {name} uses host networking or privileged mode")
    return errors
