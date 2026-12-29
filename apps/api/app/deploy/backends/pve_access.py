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
from contextlib import contextmanager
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
# One key file PER API INSTANCE (reservation-DB owner token): instances never overwrite each other's keys.
# sshd reads the union through AuthorizedKeysCommand (infra/templates/access/bastion/cr-bastion-keys).
BASTION_KEYS_DIR = "/etc/cr-bastion/keys.d"
BASTION_KEYS_COMMAND = ("/usr/local/sbin/cr-bastion-keys", "cr")
NFT_UNIT = "cr-access-nft.service"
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
OWNER_RE = re.compile(r"^[a-f0-9]{32}$")
# cr-jump runtime allowlist (must equal the rendered spec; see training_compose).
JUMP_CAP_ADD = frozenset({"CHOWN", "SETUID", "SETGID", "SYS_CHROOT", "AUDIT_WRITE", "NET_BIND_SERVICE"})
JUMP_KEYS_TARGET = "/etc/cr-jump/authorized_keys"
# Targets may add only what the IaC generator allows (app/iac/generator.py _ALLOWED_CAP_ADD).
TARGET_CAP_ADD = frozenset({"NET_BIND_SERVICE", "CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER"})
_HOST_NAMESPACE_KEYS = ("network_mode", "pid", "ipc", "userns_mode", "uts", "cgroup")


def bastion_keys_file(owner: str) -> str:
    if not OWNER_RE.fullmatch(owner or ""):
        raise AccessError("invalid reservation owner token")
    return f"{BASTION_KEYS_DIR}/{owner}.keys"


def bastion_staging_file(owner: str) -> str:
    return bastion_keys_file(owner) + ".new"


# QGA file-write creates files 0600 root, but sshd's AuthorizedKeysCommandUser (cr-keys) must read them.
# The staged file is made 0644 BEFORE the atomic rename, so the live file is never unreadable.
BASTION_KEYS_MODE = "644 root:root"


def bastion_install_commands(owner: str) -> list[list[str]]:
    """Exact commands that turn the QGA-written staging file into the live per-instance key file."""
    staged, final = bastion_staging_file(owner), bastion_keys_file(owner)
    return [["/usr/bin/chmod", "0644", staged], ["/usr/bin/mv", "-f", staged, final]]


def bastion_readback_commands(owner: str) -> dict[str, list[str]]:
    final = bastion_keys_file(owner)
    return {"checksum": ["/usr/bin/sha256sum", final], "mode": ["/usr/bin/stat", "-c", "%a %U:%G", final]}


def normalize_caps(values: Any) -> set[str]:
    """Docker accepts NET_ADMIN, net_admin, CAP_NET_ADMIN and ALL; compare one canonical spelling."""
    if not isinstance(values, (list, tuple)):
        return set() if values in (None, "") else {"<invalid>"}
    caps = set()
    for value in values:
        name = str(value).strip().upper()
        caps.add(name[4:] if name.startswith("CAP_") else name)
    return caps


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
    # Farm-global access-IP registry (SQLite), shared by EVERY API instance that may enable training.
    registry: str = ""

    @classmethod
    def from_env(cls) -> "AccessSettings":
        return cls(enabled=os.getenv("CR_PVE_TRAINING_ENABLED", "").lower() == "true",
                   bridge=os.getenv("CR_PVE_ACCESS_BRIDGE", ""),
                   subnet=os.getenv("CR_PVE_ACCESS_SUBNET", ""),
                   bastion_ip=os.getenv("CR_PVE_ACCESS_BASTION_IP", ""),
                   jump_image=os.getenv("CR_PVE_ACCESS_JUMP_IMAGE", "cr-jump:1"),
                   key_ttl_hours=int(os.getenv("CR_PVE_ACCESS_KEY_TTL_HOURS", "8")),
                   attacker_service=os.getenv("CR_PVE_ACCESS_ATTACKER_SERVICE", "attacker"),
                   registry=os.getenv("CR_PVE_ACCESS_REGISTRY", ""))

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
        if not self.registry or not os.path.isabs(self.registry):
            raise AccessError("CR_PVE_ACCESS_REGISTRY must be the absolute path of the farm-global access-IP "
                              "registry shared by every API instance")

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


def render_bastion_authorized_keys(leases: list[Mapping[str, Any]], owner: str = "") -> str:
    """One line per active lease of ONE instance; each key may only open a channel to its own jump box."""
    lines = [f"# managed by CyberRange instance {owner or '-'}; this instance rewrites only this file\n"]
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


def permitopen_ips(text: str) -> set[str]:
    """Every address any bastion key (of any instance) may still open; these are never re-leased."""
    found = set()
    for match in re.finditer(r'permitopen="(\d{1,3}(?:\.\d{1,3}){3}):\d+"', text or ""):
        try:
            found.add(str(ipaddress.IPv4Address(match.group(1))))
        except ValueError:
            continue
    return found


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


def instance_owner(connection: sqlite3.Connection) -> str:
    row = connection.execute("SELECT value FROM pve_backend_meta WHERE key='reservation_owner'").fetchone()
    if row is None or not OWNER_RE.fullmatch(str(row[0])):
        raise AccessError("reservation database owner token is missing or invalid")
    return str(row[0])


@contextmanager
def _registry(settings: AccessSettings):
    """Farm-global IP registry, always locked AFTER the instance's reservation DB (no lock cycle)."""
    path = Path(settings.registry)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=60, isolation_level=None)
    try:
        connection.execute("PRAGMA busy_timeout=60000")
        connection.execute("BEGIN EXCLUSIVE")
        connection.execute("CREATE TABLE IF NOT EXISTS access_ip_registry (ip TEXT PRIMARY KEY, "
                           "owner TEXT NOT NULL, vmid INTEGER NOT NULL, updated_at TEXT NOT NULL)")
        yield connection
        connection.commit()
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        connection.close()


def registry_ips(settings: AccessSettings) -> dict[str, tuple[str, int]]:
    with _registry(settings) as registry:
        return {row[0]: (row[1], int(row[2]))
                for row in registry.execute("SELECT ip, owner, vmid FROM access_ip_registry").fetchall()}


def allocate_lease(connection: sqlite3.Connection, settings: AccessSettings, *, vmid: int,
                   scenario_id: str, host_id: str, key: StudentKey,
                   farm_used: set[str] | frozenset[str] = frozenset()) -> dict[str, Any]:
    """Durably reserve one access IP, unique across the whole farm.

    An address is unavailable while ANY instance's registry entry, ANY local lease (active or
    revoke_pending) or ANY live farm evidence (a worker's access_ip, a bastion permitopen of any
    instance) names it. It becomes available only after delete_lease, i.e. after the bastion confirmed.
    """
    ensure_schema(connection)
    if lease_for(connection, vmid) is not None:
        raise AccessError("worker VMID already holds an access lease; reconcile before reuse")
    owner = instance_owner(connection)
    now = datetime.now(timezone.utc)
    with _registry(settings) as registry:
        used = {row[0] for row in registry.execute("SELECT ip FROM access_ip_registry").fetchall()}
        used |= {lease["ip"] for lease in leases(connection)} | set(farm_used)
        free = [ip for ip in settings.pool() if ip not in used]
        if not free:
            raise AccessError("access IP pool is exhausted")
        ip = free[0]
        registry.execute("INSERT INTO access_ip_registry(ip, owner, vmid, updated_at) VALUES(?,?,?,?)",
                         (ip, owner, vmid, now.isoformat()))
    # Registry committed FIRST: a crash before the local row leaves the address held farm-wide (an
    # orphan registry row that prune_registry frees once proven unused), never handed out twice.
    lease = {"vmid": vmid, "ip": ip, "scenario_id": scenario_id, "host_id": host_id,
             "public_key": key.public_key, "fingerprint": key.fingerprint,
             "expires_at": (now + timedelta(hours=settings.key_ttl_hours)).replace(microsecond=0).isoformat(),
             "state": "active"}
    connection.execute("INSERT INTO pve_access_leases(vmid, ip, scenario_id, host_id, public_key, "
                       "fingerprint, expires_at, state, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                       (vmid, ip, scenario_id, host_id, key.public_key, key.fingerprint,
                        lease["expires_at"], "active", now.isoformat()))
    _commit(connection)
    return lease


def prune_registry(connection: sqlite3.Connection, settings: AccessSettings, *,
                   confirmed_absent: set[str]) -> None:
    """Free this instance's registry rows that have no local lease AND whose address the bastion
    confirmed holds no key (confirmed_absent = pool minus every permitopen of every instance)."""
    owner = instance_owner(connection)
    local = {lease["ip"] for lease in leases(connection)}
    with _registry(settings) as registry:
        for ip, in registry.execute("SELECT ip FROM access_ip_registry WHERE owner=?", (owner,)).fetchall():
            if ip not in local and ip in confirmed_absent:
                registry.execute("DELETE FROM access_ip_registry WHERE ip=? AND owner=?", (ip, owner))


def mark_revoke_pending(connection: sqlite3.Connection, vmid: int) -> None:
    connection.execute("UPDATE pve_access_leases SET state='revoke_pending', updated_at=? WHERE vmid=?",
                       (datetime.now(timezone.utc).isoformat(), vmid))
    _commit(connection)


def delete_lease(connection: sqlite3.Connection, vmid: int, settings: AccessSettings) -> None:
    """Only for a revoke_pending lease whose bastion removal was CONFIRMED (or never published)."""
    lease = lease_for(connection, vmid)
    if lease is None or lease["state"] != "revoke_pending":
        return
    owner = instance_owner(connection)
    with _registry(settings) as registry:
        connection.execute("DELETE FROM pve_access_leases WHERE vmid=? AND state='revoke_pending'", (vmid,))
        registry.execute("DELETE FROM access_ip_registry WHERE ip=? AND owner=? AND vmid=?",
                         (lease["ip"], owner, vmid))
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
        problems = target_privilege_errors(name, service)
        if problems:
            raise AccessError("; ".join(problems))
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


def expected_nft_rules(iface: str, ip: str) -> dict[str, list[list[dict[str, Any]]]]:
    """The exact `nft -j` rule expressions render_guest_nft produces (nftables 1.1.x JSON schema 1).

    Captured from a real `nft -f` + `nft -j list table` of the rendered ruleset; any other rule,
    order, chain, set or policy in the table fails the readback (fail closed on drift)."""
    def meta(key: str, right: Any) -> dict[str, Any]:
        return {"match": {"op": "==", "left": {"meta": {"key": key}}, "right": right}}
    established = {"match": {"op": "in", "left": {"ct": {"key": "state"}}, "right": ["established", "related"]}}
    both = {"set": [iface, ACCESS_DOCKER_BRIDGE]}
    return {
        "input": [[meta("iifname", both), established, {"accept": None}],
                  [meta("iifname", both), {"drop": None}]],
        "forward": [[meta("iifname", iface), meta("oifname", ACCESS_DOCKER_BRIDGE),
                     {"match": {"op": "==", "left": {"payload": {"protocol": "tcp", "field": "dport"}}, "right": 22}},
                     {"match": {"op": "in", "left": {"ct": {"key": "status"}}, "right": "dnat"}},
                     {"match": {"op": "==", "left": {"ct": {"key": "ip daddr", "dir": "original"}},
                                "right": str(ipaddress.IPv4Address(ip))}},
                     {"match": {"op": "==", "left": {"ct": {"key": "proto-dst", "dir": "original"}},
                                "right": ACCESS_SSH_PORT}},
                     {"accept": None}],
                    [meta("iifname", iface), {"drop": None}],
                    [meta("oifname", iface), established, {"accept": None}],
                    [meta("oifname", iface), {"drop": None}]],
        "output": [[meta("oifname", iface), established, {"accept": None}],
                   [meta("oifname", iface), {"drop": None}]],
    }


def nft_errors(ruleset_json: str, iface: str, ip: str | None = None) -> list[str]:
    """Read back `nft -j list table inet cr_access` and require it to EQUAL the rendered ruleset.

    The isolation report always passes the leased `ip`. Without it, the structure is still compared
    exactly, using the address found in the listing's DNAT rule."""
    try:
        items = json.loads(ruleset_json).get("nftables", [])
        if not isinstance(items, list):
            raise ValueError
    except (TypeError, ValueError, AttributeError):
        return ["guest access nftables table is unreadable"]
    chains: dict[str, Any] = {}
    rules: dict[str, list[Any]] = {}
    tables = 0
    for item in items:
        if not isinstance(item, dict) or len(item) != 1:
            return ["guest access nftables listing has an unexpected object"]
        kind, body = next(iter(item.items()))
        if kind == "metainfo":
            continue
        if not isinstance(body, dict):
            return ["guest access nftables listing has an unexpected object"]
        if kind == "table" and body.get("family") == "inet" and body.get("name") == NFT_TABLE:
            tables += 1
        elif kind == "chain" and body.get("table") == NFT_TABLE:
            chains[str(body.get("name"))] = body
        elif kind == "rule" and body.get("table", NFT_TABLE) == NFT_TABLE:
            rules.setdefault(str(body.get("chain")), []).append(body.get("expr"))
        else:
            return [f"guest access nftables table holds an unexpected {kind}"]
    errors = []
    if tables != 1:
        errors.append("guest access nftables table is missing")
    if set(chains) != {"input", "forward", "output"}:
        errors.append("guest access nftables chains are not exactly input/forward/output")
    for name, chain in chains.items():
        if (chain.get("type") != "filter" or chain.get("hook") != name or chain.get("prio") != -10
                or chain.get("policy") != "accept" or chain.get("family") != "inet"):
            errors.append(f"guest access nftables chain {name} has the wrong hook, priority or policy")
    if ip is None:
        found = re.search(r'"key": "ip daddr", "dir": "original"\}\}, "right": "([0-9.]+)"',
                          json.dumps(rules.get("forward", []), sort_keys=False))
        try:
            ip = str(ipaddress.IPv4Address(found.group(1))) if found else ""
        except ValueError:
            ip = ""
        if not ip:
            return errors + ["guest access nftables DNAT rule is missing"]
    expected = expected_nft_rules(iface, ip)
    canonical = lambda value: json.dumps(value, sort_keys=True)
    if {name: [canonical(rule) for rule in rules.get(name, [])] for name in set(expected) | set(rules)} != \
            {name: [canonical(rule) for rule in expected.get(name, [])] for name in set(expected) | set(rules)}:
        errors.append("guest access nftables rules differ from the rendered ruleset")
    return errors


def nft_unit_errors(show_output: str) -> list[str]:
    """`systemctl show cr-access-nft.service`: the boot-time unit re-applies layer 3 before Docker."""
    props: dict[str, str] = {}
    for line in str(show_output or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            props[key.strip()] = value.strip()
    errors = []
    if props.get("UnitFileState") != "enabled":
        errors.append(f"{NFT_UNIT} is not enabled (template must ship it; see ws-access-ops.md §5)")
    if props.get("ActiveState") != "active":
        errors.append(f"{NFT_UNIT} is not active")
    if "docker.service" not in props.get("Before", "").split():
        errors.append(f"{NFT_UNIT} is not ordered before docker.service")
    if f"argv[]=/usr/sbin/nft -f {NFT_GUEST} " not in props.get("ExecStart", "") + " ":
        errors.append(f"{NFT_UNIT} does not apply {NFT_GUEST}")
    return errors


def _flag(value: Any) -> bool:
    return value is True or str(value).strip().lower() in {"1", "true", "yes"}


def _no_new_privileges(options: Any) -> bool:
    values = [str(item).strip().lower().replace("=", ":") for item in options] if isinstance(options, list) else []
    return any(item in {"no-new-privileges", "no-new-privileges:true"} for item in values)


def _unconfined(options: Any) -> bool:
    return isinstance(options, list) and any("unconfined" in str(item).lower() for item in options)


JUMP_SYSCTLS = {"net.ipv4.ip_forward": "0"}


def _sysctl_map(sysctls: Any) -> dict[str, str] | None:
    """Canonical {key: value}; any unexpected key (e.g. net.ipv4.conf.all.forwarding) makes it differ."""
    if isinstance(sysctls, Mapping):
        return {str(key).strip(): str(value).strip() for key, value in sysctls.items()}
    if isinstance(sysctls, list):
        result = {}
        for item in sysctls:
            name, sep, value = str(item).partition("=")
            if not sep:
                return None
            result[name.strip()] = value.strip()
        return result
    return None


def _sysctl(sysctls: Any, key: str) -> str | None:
    if isinstance(sysctls, Mapping):
        value = sysctls.get(key)
        return None if value is None else str(value)
    if isinstance(sysctls, list):
        for item in sysctls:
            name, sep, value = str(item).partition("=")
            if sep and name.strip() == key:
                return value.strip()
    return None


def _host_namespace(service: Mapping[str, Any]) -> list[str]:
    return [key for key in _HOST_NAMESPACE_KEYS if service.get(key) not in (None, "", "private")]


def target_privilege_errors(name: str, service: Any) -> list[str]:
    """A target that could reach VM root (and so remove layers 1-3) is refused in training mode.
    Mirrors the IaC generator's rules, re-applied here because ProxmoxBackend.up trusts its input."""
    if not isinstance(service, Mapping):
        return [f"target service {name} is not a mapping"]
    errors = []
    if _flag(service.get("privileged")):
        errors.append(f"target service {name} is privileged")
    for key in _host_namespace(service):
        errors.append(f"target service {name} sets {key}")
    for key in ("devices", "volumes", "volumes_from", "device_cgroup_rules"):
        if service.get(key):
            errors.append(f"target service {name} sets {key}")
    caps = normalize_caps(service.get("cap_add"))
    if not caps <= TARGET_CAP_ADD:
        errors.append(f"target service {name} adds capabilities outside the allowed set: {sorted(caps - TARGET_CAP_ADD)}")
    if _unconfined(service.get("security_opt")):
        errors.append(f"target service {name} disables a security profile")
    return errors


def _jump_volume_ok(volumes: Any) -> bool:
    if not isinstance(volumes, list) or len(volumes) != 1:
        return False
    volume = volumes[0]
    if isinstance(volume, str):
        return volume == f"{JUMP_KEYS_GUEST}:{JUMP_KEYS_TARGET}:ro"
    return (isinstance(volume, Mapping) and volume.get("type") == "bind" and volume.get("source") == JUMP_KEYS_GUEST
            and volume.get("target") == JUMP_KEYS_TARGET and volume.get("read_only") is True)


def jump_spec_errors(service: Any, ip: str) -> list[str]:
    """cr-jump declaration (`docker compose config`) must equal the rendered spec (allowlist)."""
    if not isinstance(service, Mapping):
        return ["cr-jump service is unreadable"]
    errors = []
    attached = service.get("networks")
    if ACCESS_NETWORK not in set(attached if isinstance(attached, (list, dict)) else []):
        errors.append("cr-jump is not attached to the access network")
    ports = service.get("ports") or []
    published = [(str(p.get("host_ip")), str(p.get("published")), int(p.get("target", 0)), p.get("protocol", "tcp"))
                 for p in ports if isinstance(p, Mapping)]
    if published != [(ip, str(ACCESS_SSH_PORT), 22, "tcp")] or len(published) != len(ports):
        errors.append("cr-jump must publish exactly <access IP>:2222 -> 22/tcp")
    if "ALL" not in normalize_caps(service.get("cap_drop")):
        errors.append("cr-jump must drop all capabilities")
    if normalize_caps(service.get("cap_add")) != JUMP_CAP_ADD:
        errors.append("cr-jump capabilities differ from the allowlist (no ALL/NET_ADMIN/NET_RAW/SYS_ADMIN)")
    if not _no_new_privileges(service.get("security_opt")) or _unconfined(service.get("security_opt")):
        errors.append("cr-jump must run with no-new-privileges and its default security profiles")
    if _sysctl_map(service.get("sysctls")) != JUMP_SYSCTLS:
        errors.append("cr-jump sysctls must be exactly net.ipv4.ip_forward=0 (nothing else)")
    if not _jump_volume_ok(service.get("volumes")):
        errors.append("cr-jump must mount only its authorized_keys file, read-only")
    if _flag(service.get("privileged")) or _host_namespace(service) or service.get("devices") \
            or service.get("volumes_from"):
        errors.append("cr-jump must not be privileged or share host namespaces/devices")
    return errors


def jump_hostconfig_errors(hostconfig: Any, ip: str) -> list[str]:
    """cr-jump RUNTIME (`docker inspect .HostConfig`) must match the same allowlist."""
    if not isinstance(hostconfig, Mapping):
        return ["cr-jump runtime configuration is unreadable"]
    errors = []
    if hostconfig.get("Privileged") is not False:
        errors.append("cr-jump runtime is privileged (or unproven)")
    if "ALL" not in normalize_caps(hostconfig.get("CapDrop")):
        errors.append("cr-jump runtime does not drop all capabilities")
    if not normalize_caps(hostconfig.get("CapAdd")) <= JUMP_CAP_ADD:
        errors.append("cr-jump runtime holds a capability outside the allowlist")
    if not _no_new_privileges(hostconfig.get("SecurityOpt")) or _unconfined(hostconfig.get("SecurityOpt")):
        errors.append("cr-jump runtime lacks no-new-privileges or disables a security profile")
    if _sysctl_map(hostconfig.get("Sysctls")) != JUMP_SYSCTLS:
        errors.append("cr-jump runtime sysctls are not exactly net.ipv4.ip_forward=0 (nothing else)")
    for key in ("PidMode", "IpcMode", "UsernsMode", "UTSMode", "NetworkMode"):
        value = str(hostconfig.get(key) or "")
        if value == "host" or value.startswith("container:"):
            errors.append(f"cr-jump runtime shares the host/another container's {key}")
    if hostconfig.get("Devices"):
        errors.append("cr-jump runtime has devices")
    mounts = [(m.get("Type"), m.get("Source"), m.get("Target"), bool(m.get("ReadOnly")))
              for m in hostconfig.get("Mounts") or [] if isinstance(m, Mapping)]
    for bind in hostconfig.get("Binds") or []:
        parts = str(bind).split(":")
        mounts.append(("bind", parts[0], parts[1] if len(parts) > 1 else "", "ro" in parts[2:]))
    if mounts != [("bind", JUMP_KEYS_GUEST, JUMP_KEYS_TARGET, True)]:
        errors.append("cr-jump runtime mounts more than its read-only authorized_keys file")
    bindings = hostconfig.get("PortBindings")
    if bindings != {"22/tcp": [{"HostIp": ip, "HostPort": str(ACCESS_SSH_PORT)}]}:
        errors.append("cr-jump runtime publishes something other than <access IP>:2222 -> 22/tcp")
    return errors


def compose_errors(compose_document: Mapping[str, Any], scenario_id: str, ip: str) -> list[str]:
    """Guest `docker compose config` proof: only cr-jump touches the access network or publishes a port,
    cr-jump equals its allowlisted spec, and no target can reach VM root."""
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
    if JUMP_SERVICE not in services:
        errors.append("cr-jump service is missing")
    for name, service in services.items():
        if name == JUMP_SERVICE:
            errors.extend(jump_spec_errors(service, ip))
            continue
        attached = service.get("networks") if isinstance(service, Mapping) else None
        attached = set(attached if isinstance(attached, (list, dict)) else [])
        if ACCESS_NETWORK in attached:
            errors.append(f"target service {name} is attached to the access network")
        if isinstance(service, Mapping) and service.get("ports"):
            errors.append(f"target service {name} publishes a port")
        errors.extend(target_privilege_errors(name, service))
    return errors


# =========================================================================== kali-lab mode (two VMs per lab)
#
#   student --in-browser terminal (QGA)--> Kali VM (.1) ---- vmbr991 /30 ---- Target VM (.2)
#
# Separate from the SSH training mode above: no bastion, no keys, no per-VM firewall rules. The guarantee is
# EGRESS isolation: vmbr991 has no uplink and no host address, each VM has exactly one NIC on it, and no
# guest has a default route. Cross-lab filtering on the shared bridge is out of scope (owner decision).

KALI_LAB_MODE = "kali-lab"
KALI_BRIDGE = "vmbr991"
KALI_TEMPLATE_VMID = 900001
KALI_TEMPLATE_NAME = "cr-kali-template"
KALI_TEMPLATE_TAGS = frozenset({"cyberrange", "cr-template", "cr-role-kali", "cr-inst-codex-20261115"})
ROLE_ATTACKER, ROLE_TARGET = "attacker", "target"
NETPLAN_GUEST = "/etc/netplan/50-cloud-init.yaml"
PUBLISH_PREFIX = "cr-pub-"
MAX_TARGET_PORTS = 32
_KALI_SPACE = ipaddress.IPv4Network("10.0.0.0/8")
_SERVICE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


@dataclass(frozen=True)
class KaliLabSettings:
    enabled: bool
    template_vmid: int = KALI_TEMPLATE_VMID
    bridge: str = KALI_BRIDGE
    subnet_base: str = "10.66.0.0/16"
    # The SSH training mode puts a LAN-connected bastion on the same bridge; the two never coexist.
    training_enabled: bool = False

    @classmethod
    def from_env(cls) -> "KaliLabSettings":
        try:
            template = int(os.getenv("CR_PVE_KALI_TEMPLATE_VMID", str(KALI_TEMPLATE_VMID)))
        except ValueError:
            template = -1       # refused by validate()
        return cls(enabled=os.getenv("CR_PVE_KALI_ENABLED", "").strip().lower() == "true",
                   template_vmid=template,
                   bridge=os.getenv("CR_PVE_ACCESS_BRIDGE") or KALI_BRIDGE,
                   subnet_base=os.getenv("CR_PVE_KALI_SUBNET_BASE") or "10.66.0.0/16",
                   training_enabled=os.getenv("CR_PVE_TRAINING_ENABLED", "").strip().lower() == "true")

    @property
    def network(self) -> ipaddress.IPv4Network:
        return ipaddress.IPv4Network(self.subnet_base, strict=True)

    def validate(self) -> None:
        if not self.enabled:
            raise AccessError("kali-lab deploy mode is disabled (CR_PVE_KALI_ENABLED is not true)")
        if self.training_enabled:
            raise AccessError("kali-lab mode cannot share the access bridge with the SSH training mode; "
                              "unset CR_PVE_TRAINING_ENABLED")
        if self.bridge != KALI_BRIDGE:
            raise AccessError(f"CR_PVE_ACCESS_BRIDGE must be {KALI_BRIDGE} for kali-lab mode")
        if self.template_vmid != KALI_TEMPLATE_VMID:
            raise AccessError(f"CR_PVE_KALI_TEMPLATE_VMID must be {KALI_TEMPLATE_VMID}")
        try:
            network = self.network
        except ValueError:
            raise AccessError("CR_PVE_KALI_SUBNET_BASE is not a valid IPv4 network") from None
        if not network.subnet_of(_KALI_SPACE) or not 16 <= network.prefixlen <= 30:
            raise AccessError("CR_PVE_KALI_SUBNET_BASE must be a /16 to /30 network inside 10.0.0.0/8")


def kali_vm_host_ids(lab_host_id: str) -> dict[str, str]:
    """Each VM of a lab holds its own durable reservation, under its own host id."""
    return {ROLE_ATTACKER: f"{lab_host_id}-kali", ROLE_TARGET: f"{lab_host_id}-target"}


def kali_net0_value(settings: KaliLabSettings) -> str:
    return f"virtio,bridge={settings.bridge},firewall=1"


def disable_ipv6_command(iface: str) -> list[str]:
    """Drops a link-local address the kernel already created. Defense in depth: root on Kali can undo it."""
    if not _IFACE_RE.fullmatch(iface or "") or iface == "lo":
        raise AccessError("invalid guest interface name")
    return ["/usr/sbin/sysctl", "-w", f"net/ipv6/conf/{iface}/disable_ipv6=1"]


def ensure_kali_schema(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS pve_kali_labs ("
        "scenario_id TEXT NOT NULL, host_id TEXT NOT NULL, lab_nonce TEXT NOT NULL, "
        "subnet TEXT NOT NULL UNIQUE, "
        "kali_vmid INTEGER NOT NULL UNIQUE CHECK(kali_vmid BETWEEN 900100 AND 900999), "
        "target_vmid INTEGER NOT NULL UNIQUE CHECK(target_vmid BETWEEN 900100 AND 900999), "
        "ports_json TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('creating','active','deleting')), "
        "updated_at TEXT NOT NULL, PRIMARY KEY(scenario_id, host_id), CHECK(kali_vmid <> target_vmid))")


def kali_labs(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pve_kali_labs'").fetchone() is None:
        return []
    keys = ("scenario_id", "host_id", "lab_nonce", "subnet", "kali_vmid", "target_vmid", "ports_json", "state")
    labs = []
    for row in connection.execute(f"SELECT {', '.join(keys)} FROM pve_kali_labs ORDER BY kali_vmid").fetchall():
        lab = dict(zip(keys, row))
        hosts = list(ipaddress.IPv4Network(lab["subnet"]).hosts())
        lab.update(kali_ip=str(hosts[0]), target_ip=str(hosts[1]), ports=json.loads(lab.pop("ports_json")))
        labs.append(lab)
    return labs


def kali_lab(connection: sqlite3.Connection, scenario_id: str, host_id: str) -> dict[str, Any] | None:
    return next((lab for lab in kali_labs(connection)
                 if lab["scenario_id"] == scenario_id and lab["host_id"] == host_id), None)


def allocate_kali_lab(connection: sqlite3.Connection, settings: KaliLabSettings, *, scenario_id: str, host_id: str,
                      lab_nonce: str, kali_vmid: int, target_vmid: int, ports: list[dict[str, Any]],
                      farm_used: set[str] | frozenset[str] = frozenset()) -> dict[str, Any]:
    """Durably reserve the first free /30 and both VMIDs. ``farm_used`` holds addresses seen on live VMs of
    any API instance. The /30 stays taken until free_kali_lab, i.e. until both VMs are proven gone."""
    ensure_kali_schema(connection)
    taken = {lab["subnet"] for lab in kali_labs(connection)}
    used = {ipaddress.IPv4Address(ip) for ip in farm_used}
    subnet = next((net for net in settings.network.subnets(new_prefix=30)
                   if str(net) not in taken and not any(ip in net for ip in used)), None)
    if subnet is None:
        raise AccessError("kali-lab subnet pool is exhausted")
    try:
        connection.execute(
            "INSERT INTO pve_kali_labs(scenario_id, host_id, lab_nonce, subnet, kali_vmid, target_vmid, ports_json, "
            "state, updated_at) VALUES(?,?,?,?,?,?,?,'creating',?)",
            (scenario_id, host_id, lab_nonce, str(subnet), kali_vmid, target_vmid,
             json.dumps(ports, sort_keys=True), datetime.now(timezone.utc).isoformat()))
    except sqlite3.IntegrityError:
        raise AccessError("this lab, one of its VMIDs, or its subnet is already reserved") from None
    _commit(connection)
    return kali_lab(connection, scenario_id, host_id)


def set_kali_lab_state(connection: sqlite3.Connection, scenario_id: str, host_id: str, state: str) -> None:
    connection.execute("UPDATE pve_kali_labs SET state=?, updated_at=? WHERE scenario_id=? AND host_id=?",
                       (state, datetime.now(timezone.utc).isoformat(), scenario_id, host_id))
    _commit(connection)


def free_kali_lab(connection: sqlite3.Connection, scenario_id: str, host_id: str) -> None:
    """Release the /30, after the caller proved on the node that both VMs are gone.

    Refused while either VM still holds its reservation. Another worker may already reuse a freed VMID."""
    if kali_lab(connection, scenario_id, host_id) is None:
        return
    if connection.execute("SELECT 1 FROM pve_worker_reservations WHERE scenario_id=? AND host_id IN (?,?)",
                          (scenario_id, *kali_vm_host_ids(host_id).values())).fetchone():
        raise AccessError("a lab VM is still reserved; the /30 is retained")
    connection.execute("DELETE FROM pve_kali_labs WHERE scenario_id=? AND host_id=?", (scenario_id, host_id))
    _commit(connection)


def kali_nic_errors(config: Mapping[str, Any], settings: KaliLabSettings) -> list[str]:
    """PVE-config proof for one lab VM: exactly one virtio NIC on vmbr991, firewall=1, no gateway or DHCP."""
    nics = {key: value for key, value in config.items() if re.fullmatch(r"net\d+", str(key)) and value}
    if set(nics) != {"net0"}:
        return [f"lab VM must have exactly one NIC (net0); found {sorted(nics) or 'none'}"]
    errors: list[str] = []
    net = parse_net(str(nics["net0"]))
    if (net.get("model") != "virtio" or net.get("bridge") != KALI_BRIDGE or settings.bridge != KALI_BRIDGE
            or net.get("firewall") != "1"):
        errors.append(f"net0 must be virtio on {KALI_BRIDGE} with firewall=1")
    if not re.fullmatch(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}", net.get("macaddr", "")):
        errors.append("net0 has no valid MAC address")
    if set(net) - {"model", "macaddr", "bridge", "firewall"}:
        errors.append("net0 carries unexpected options")
    for key, value in config.items():
        if re.fullmatch(r"ipconfig\d+", str(key)) and value and re.search(r"gw6?=|dhcp|auto", str(value)):
            errors.append(f"{key} must not configure a gateway or DHCP")
    return errors


def render_netplan(iface: str, ip: str) -> str:
    """Static /30 address only: no gateway, no routes, no IPv6, nothing that could learn a default route."""
    if not _IFACE_RE.fullmatch(iface or "") or iface == "lo":
        raise AccessError("invalid guest interface name")
    return ("network:\n  version: 2\n  ethernets:\n"
            f"    {iface}:\n      dhcp4: false\n      dhcp6: false\n      accept-ra: false\n"
            "      link-local: []\n"
            f"      addresses: [\"{ipaddress.IPv4Address(ip)}/30\"]\n")


def netplan_allowed(content: Any, settings: KaliLabSettings) -> bool:
    """True only for exactly what render_netplan produces, with a usable /30 host of the lab pool."""
    try:
        [(iface, body)] = yaml.safe_load(content)["network"]["ethernets"].items()
        [address] = body["addresses"]
        interface = ipaddress.IPv4Interface(address)
        return (interface.ip in settings.network and interface.ip in set(interface.network.hosts())
                and content == render_netplan(iface, str(interface.ip)))
    except (AccessError, AttributeError, KeyError, TypeError, ValueError, yaml.YAMLError):
        return False


def guest_network_errors(addr: Mapping[str, Any], route4: Mapping[str, Any], route6: Mapping[str, Any],
                         mac: str, ip: str) -> list[str]:
    """Guest proof from `ip -j addr show` and `ip -j -4/-6 route show default`."""
    errors: list[str] = []
    for label, result in (("IPv4", route4), ("IPv6", route6)):
        try:
            routes = json.loads(result.get("stdout") or "[]") if int(result.get("exitcode", 1)) == 0 else None
        except (TypeError, ValueError):
            routes = None
        if routes != []:
            errors.append(f"guest has an {label} default route (or it is unreadable)")
    try:
        rows = json.loads(addr.get("stdout") or "") if int(addr.get("exitcode", 1)) == 0 else []
        assigned = [[(info.get("local"), info.get("prefixlen")) for info in row.get("addr_info", [])]
                    for row in rows if mac and str(row.get("address", "")).lower() == mac.lower()]
    except (AttributeError, TypeError, ValueError):
        assigned = []
    if assigned != [[(ip, 30)]]:
        errors.append("guest interface must hold exactly the lab's static /30 address and no IPv6 address")
    return errors


# ===================================================================== windows-target mode (single Windows VM)
#
#   validator / in-browser terminal --QGA (virtio-serial)--> Windows Server VM --net0(e1000)-- vmbr991 (no uplink)
#
# One Windows guest per host, a linked clone of the protected template 80000 (never modified or deleted). Its
# only NIC is on the isolated lab bridge vmbr991, which has no uplink and no host address, so the guest has no
# path off the node. Management (health, exec, terminal) uses the QEMU guest agent over virtio-serial, never the
# network, so no guest IP or gateway is configured. AD and Horizon are OUT of scope (B4 design 2/7): they stay
# "需 Windows VM / 需外部環境 / 無法重現" and are not provisioned here.

WIN_TARGET_MODE = "windows-target"
WIN_TEMPLATE_VMID = 80000
WIN_TEMPLATE_NAME = "WindowsServer2019"
WIN_ROLE = "windows"
WIN_BRIDGE = KALI_BRIDGE            # vmbr991: the isolated lab bridge with no uplink and no host address
WIN_VCPUS = 4
WIN_MEMORY_MIB = 4096
WIN_NIC_MODEL = "e1000"             # the live-proven Windows template boots with an e1000 adapter, not virtio
WIN_OS_RELEASE = "2019"
WIN_DISK_GIB = 32                   # the template's actual disk; a linked clone is not resized here
# The ONE guest this backend deploys. A plan that names any other template, OS, release or size is refused at
# generation and again at up: nothing is silently replaced by this spec.
WIN_GUEST_SPEC: dict[str, Any] = {"os_family": "windows", "os_release": WIN_OS_RELEASE,
                                  "template_vmid": WIN_TEMPLATE_VMID, "cpu": WIN_VCPUS,
                                  "memory_mib": WIN_MEMORY_MIB, "disk_gib": WIN_DISK_GIB}


def windows_guest_spec_errors(guest: Any) -> list[str]:
    """Why a planned guest is not exactly the guest the windows-target backend deploys ([] = identical)."""
    if not isinstance(guest, Mapping):
        return ["guest spec is missing"]
    errors = []
    for key, expected in WIN_GUEST_SPEC.items():
        value = guest.get(key)
        if isinstance(value, bool) or type(value) is not type(expected) or value != expected:
            errors.append(f"guest.{key} must be {expected!r} for the windows-target backend, not {value!r}")
    return errors


def windows_identity_errors(description: Mapping[str, Any]) -> list[str]:
    """Why an owned VM's description is not a windows-target guest ([] = it is one)."""
    expected = {"deploy_mode": WIN_TARGET_MODE, "lab_role": WIN_ROLE, "template": WIN_TEMPLATE_VMID}
    return [f"{key} is {description.get(key)!r}, not {value!r}" for key, value in expected.items()
            if description.get(key) != value]


def windows_reservation_errors(held: Mapping[str, Any]) -> list[str]:
    """Why a durable reservation was not created by windows-target mode ([] = it was).

    The source metadata and recovery identity are written before the clone request, so they exist for every
    lifecycle state, including an interrupted clone that has no CyberRange description yet."""
    errors = []
    for column in ("source_metadata_json", "recovery_identity_json"):
        try:
            value = json.loads(held.get(column) or "")
        except (TypeError, ValueError):
            value = None
        if not isinstance(value, dict) or value.get("template_vmid") != WIN_TEMPLATE_VMID:
            errors.append(f"reservation {column} does not name the Windows template {WIN_TEMPLATE_VMID}")
    return errors


@dataclass(frozen=True)
class WindowsTargetSettings:
    enabled: bool
    template_vmid: int = WIN_TEMPLATE_VMID
    bridge: str = WIN_BRIDGE
    cpu: int = WIN_VCPUS
    memory_mib: int = WIN_MEMORY_MIB
    # The SSH training mode puts a LAN-connected bastion on the same bridge; the two never coexist.
    training_enabled: bool = False

    @classmethod
    def from_env(cls) -> "WindowsTargetSettings":
        try:
            template = int(os.getenv("CR_PVE_WINDOWS_TEMPLATE_VMID", str(WIN_TEMPLATE_VMID)))
        except ValueError:
            template = -1       # refused by validate()
        return cls(enabled=os.getenv("CR_PVE_WINDOWS_ENABLED", "").strip().lower() == "true",
                   template_vmid=template,
                   bridge=os.getenv("CR_PVE_ACCESS_BRIDGE") or WIN_BRIDGE,
                   training_enabled=os.getenv("CR_PVE_TRAINING_ENABLED", "").strip().lower() == "true")

    def validate(self) -> None:
        if not self.enabled:
            raise AccessError("windows-target deploy mode is disabled (CR_PVE_WINDOWS_ENABLED is not true)")
        if self.training_enabled:
            raise AccessError("windows-target mode cannot share the access bridge with the SSH training mode; "
                              "unset CR_PVE_TRAINING_ENABLED")
        if self.bridge != WIN_BRIDGE:
            raise AccessError(f"CR_PVE_ACCESS_BRIDGE must be {WIN_BRIDGE} for windows-target mode")
        if self.template_vmid != WIN_TEMPLATE_VMID:
            raise AccessError(f"CR_PVE_WINDOWS_TEMPLATE_VMID must be {WIN_TEMPLATE_VMID}")
        if self.cpu != WIN_VCPUS or self.memory_mib != WIN_MEMORY_MIB:
            raise AccessError("windows-target CPU/memory are fixed at the approved 4 vCPU / 4096 MiB limits")


def windows_vm_host_id(host_id: str) -> str:
    """One VM per host; the durable reservation is keyed by this host id directly."""
    return host_id


def windows_net0_value(settings: WindowsTargetSettings) -> str:
    """Exactly one e1000 NIC on the isolated lab bridge with the PVE firewall hook enabled. PVE adds the MAC."""
    return f"{WIN_NIC_MODEL},bridge={settings.bridge},firewall=1"


def windows_nic_errors(config: Mapping[str, Any], settings: WindowsTargetSettings) -> list[str]:
    """Isolation guard for the Windows VM: exactly one e1000 NIC on vmbr991, firewall=1, and NEVER vmbr0.

    Rejects a second NIC, a NIC on vmbr0, and any non-lab bridge, so the guest can never reach host
    networking or the uplink. No gateway or DHCP may be configured."""
    nics = {key: value for key, value in config.items() if re.fullmatch(r"net\d+", str(key)) and value}
    if set(nics) != {"net0"}:
        return [f"windows VM must have exactly one NIC (net0); found {sorted(nics) or 'none'}"]
    errors: list[str] = []
    net = parse_net(str(nics["net0"]))
    if net.get("bridge") == "vmbr0":
        errors.append("net0 must NOT be on vmbr0 (host/uplink bridge)")
    if net.get("bridge") != WIN_BRIDGE or settings.bridge != WIN_BRIDGE:
        errors.append(f"net0 must be on the isolated bridge {WIN_BRIDGE}")
    if net.get("model") != WIN_NIC_MODEL or net.get("firewall") != "1":
        errors.append(f"net0 must be an {WIN_NIC_MODEL} NIC with firewall=1")
    if not re.fullmatch(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}", net.get("macaddr", "")):
        errors.append("net0 has no valid MAC address")
    if set(net) - {"model", "macaddr", "bridge", "firewall"}:
        errors.append("net0 carries unexpected options")
    for key, value in config.items():
        if re.fullmatch(r"ipconfig\d+", str(key)) and value and re.search(r"gw6?=|dhcp|auto", str(value)):
            errors.append(f"{key} must not configure a gateway or DHCP")
    return errors


def validate_target_ports(ports: Any, services: Mapping[str, Any]) -> list[dict[str, Any]]:
    """[{service, port, published, protocol}]: which container ports the Target publishes on its lab address."""
    if not isinstance(ports, list) or not 1 <= len(ports) <= MAX_TARGET_PORTS:
        raise AccessError(f"kali-lab mode needs 1-{MAX_TARGET_PORTS} target ports")
    result: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for item in ports:
        if not isinstance(item, Mapping) or set(item) != {"service", "port", "published", "protocol"}:
            raise AccessError("target port entry is invalid")
        numbers = (item["port"], item["published"])
        if (item["service"] not in services or item["protocol"] not in {"tcp", "udp"}
                or any(isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 65535 for n in numbers)):
            raise AccessError("target port entry names an unknown service, protocol or port")
        if (item["published"], item["protocol"]) in seen:
            raise AccessError("target ports publish the same port twice")
        seen.add((item["published"], item["protocol"]))
        result.append(dict(item))
    return result


def publish_network(service: str) -> str:
    return f"{PUBLISH_PREFIX}{service}"


def _publish_options() -> dict[str, str]:
    return {MASQ_OPT: "false"}


def kali_target_compose(parsed: Mapping[str, Any], scenario_id: str, ip: str,
                        ports: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    """Publish the chosen ports on the Target's lab address only.

    Docker cannot publish from an internal network, so each published service also joins its OWN
    non-masquerading bridge. The networks are separate, so publishing never links two targets.
    """
    document = json.loads(json.dumps(parsed))
    services, networks = document["services"], document["networks"]
    ports = validate_target_ports(ports, services)
    ip = str(ipaddress.IPv4Address(ip))
    for name, network in networks.items():
        if str(name).startswith(PUBLISH_PREFIX):
            raise AccessError(f"scenario may not define the reserved network {name}")
        if network.get("internal") is not True or (network.get("driver_opts") or {}).get(ISOLATED_OPT) != "isolated":
            raise AccessError(f"scenario network {name} is not internal + isolated")
    for name, service in services.items():
        problems = target_privilege_errors(name, service)
        if service.get("ports") or problems:
            raise AccessError("; ".join(problems) or f"scenario service {name} already publishes ports")
    for item in ports:
        name = item["service"]
        if not _SERVICE_RE.fullmatch(name):
            raise AccessError("invalid target service name")
        service, network = services[name], publish_network(name)
        if network not in networks:
            networks[network] = {"name": f"cr-demo-{scenario_id}-{network}", "driver": "bridge", "internal": False,
                                 "driver_opts": _publish_options()}
            if isinstance(service["networks"], list):
                service["networks"].append(network)
            else:
                service["networks"][network] = None
        service.setdefault("ports", []).append(f"{ip}:{item['published']}:{item['port']}/{item['protocol']}")
    return yaml.safe_dump(document, sort_keys=False, allow_unicode=True), document


def kali_compose_errors(document: Any, ip: str, ports: list[dict[str, Any]]) -> list[str]:
    """Guest `docker compose config` proof: exactly the recorded ports, bound to the lab address only."""
    services = document.get("services") if isinstance(document, Mapping) else None
    networks = document.get("networks") if isinstance(document, Mapping) else None
    if not isinstance(services, Mapping) or not isinstance(networks, Mapping) or not networks:
        return ["guest Compose configuration is unreadable"]
    errors: list[str] = []
    published = sorted({item["service"] for item in ports})
    if {str(name) for name in networks if str(name).startswith(PUBLISH_PREFIX)} != {publish_network(s) for s in published}:
        errors.append("publishing networks differ from the recorded target ports")
    observed = []
    for name, service in services.items():
        if not isinstance(service, Mapping):
            errors.append(f"target service {name} is unreadable")
            continue
        errors.extend(target_privilege_errors(name, service))
        attached = service.get("networks")
        attached = {str(n) for n in (attached if isinstance(attached, (list, dict)) else [])
                    if str(n).startswith(PUBLISH_PREFIX)}
        if attached != ({publish_network(name)} if name in published else set()):
            errors.append(f"target service {name} is on an unexpected publishing network")
        for port in service.get("ports") or []:
            port = port if isinstance(port, Mapping) else {}
            observed.append((name, str(port.get("host_ip")), str(port.get("published")), str(port.get("target")),
                             str(port.get("protocol", "tcp"))))
    expected = [(p["service"], ip, str(p["published"]), str(p["port"]), p["protocol"]) for p in ports]
    if sorted(observed) != sorted(expected):
        errors.append("target must publish exactly the recorded ports on its lab address")
    return errors
