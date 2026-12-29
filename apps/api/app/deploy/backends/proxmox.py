"""Proxmox runtime backend. Docker and Compose run only inside worker VMs via QGA."""
from __future__ import annotations

import hashlib
import base64
import ipaddress
import json
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

import yaml

from app.deploy.pve_client import (PveClient, PveError, PveSettings, PROTECTED_VMIDS,
                                   redact, redact_output, template_fingerprint, template_identity_ok)
from app.deploy.backends.probe_supervisor import PROBE_SUPERVISOR_PATH, PROBE_SUPERVISOR_SCRIPT
from app.deploy.backends import pve_access
from app.deploy.backends.pve_access import AccessError, AccessSettings, KaliLabSettings, WindowsTargetSettings

WORKER_MEMORY_MIB = 4096
WORKER_VCPUS = 2
WORKER_DISK_GIB = 20
# Owner-approved 2026-11-16: at most five product worker VMs (900100-900999) at once.
# Node/pool/storage preflight remains authoritative and can allow fewer than five.
MAX_WORKER_VMS = 5
OWNER = "cyberrange"
_BACKEND_INSTANCE = "codex-20261115"
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_ISOLATED_BRIDGE_OPT = "com.docker.network.bridge.gateway_mode_ipv4"
_ISOLATED_BRIDGE_OPTIONS = {_ISOLATED_BRIDGE_OPT: "isolated"}
_DEMO_APP_SOURCE = Path(__file__).resolve().parents[5] / "infra" / "templates" / "demo-app"
_DEMO_APP_GUEST = "/opt/cr-runtime/demo-app"
_COMPOSE_ENV_GUEST = "/opt/cr-runtime/compose.env"
_PROBE_ACTIVE_STATES = ("reserved", "starting", "running", "cancel_requested", "uncertain")
_PROBE_TERMINAL_STATES = ("cancelled", "completed", "failed")
# PVE hard-stops an owned worker this many seconds after a graceful shutdown request.
_SHUTDOWN_FORCE_AFTER_SECONDS = 90
_NONCE_RE = re.compile(r"^[a-f0-9]{12}$")
_OWNER_TOKEN_RE = re.compile(r"^[a-f0-9]{32}$")
DEPLOY_MODES = ("analysis", "training", pve_access.KALI_LAB_MODE)
_LAB_NETWORK_CHECKS = 20
# A harmless Windows no-op used only to confirm the QEMU guest agent answers (never a privileged/destructive op).
_WIN_QGA_PING = ["cmd.exe", "/c", "exit", "0"]


class ProxmoxBackendError(RuntimeError):
    pass


def _safe_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ProxmoxBackendError(f"invalid {label}")
    return value


def _project_name(scenario_id: str) -> str:
    return f"cr-demo-{scenario_id}"


def _compose_command(scenario_id: str, *args: str) -> list[str]:
    return ["/usr/bin/docker", "compose", "--env-file", _COMPOSE_ENV_GUEST,
            "--project-name", _project_name(scenario_id),
            "--file", "/opt/cr-runtime/docker-compose.yml", *args]


def _safe_guest_diagnostic(value: Any, secrets_to_redact: tuple[str, ...] = ()) -> str:
    text = str(redact(str(value or "")))
    for secret in secrets_to_redact:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return text[:1500]


def _pve_vm_name_id(scenario_id: str) -> str:
    """PVE VM names are DNS labels; scenario IDs may contain underscores."""
    return scenario_id.replace("_", "-")


def _data(result: Any) -> Any:
    return result.get("data", result) if isinstance(result, Mapping) else result


@contextmanager
def _placement_lock(database_path: str):
    """Serialize placement and expose the durable shared reservation database."""
    path = Path(database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=60, isolation_level=None)
    try:
        connection.execute("PRAGMA busy_timeout=60000")
        connection.execute("BEGIN EXCLUSIVE")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS pve_worker_reservations ("
            "vmid INTEGER PRIMARY KEY CHECK(vmid BETWEEN 900100 AND 900999), "
            "scenario_id TEXT NOT NULL, host_id TEXT NOT NULL, state TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, generation_id TEXT, provisional_name TEXT, clone_upid TEXT, "
            "source_metadata_json TEXT, recovery_identity_json TEXT, delete_upid TEXT, delete_intent TEXT, "
            "UNIQUE(scenario_id, host_id))"
        )
        # One random owner token per reservation database. Workers record it in their
        # description, so the orphan reaper only touches VMs this database created and
        # never the workers of another API instance that shares the farm.
        connection.execute("CREATE TABLE IF NOT EXISTS pve_backend_meta ("
                           "key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT OR IGNORE INTO pve_backend_meta(key, value) VALUES('reservation_owner', ?)",
                           (secrets.token_hex(16),))
        reservation_columns = {str(row[1]) for row in connection.execute(
            "PRAGMA table_info(pve_worker_reservations)").fetchall()}
        for column, definition in (("generation_id", "TEXT"), ("provisional_name", "TEXT"),
                                   ("clone_upid", "TEXT"), ("source_metadata_json", "TEXT"),
                                   ("recovery_identity_json", "TEXT"), ("delete_upid", "TEXT"),
                                   ("delete_intent", "TEXT")):
            if column not in reservation_columns:
                connection.execute(f"ALTER TABLE pve_worker_reservations ADD COLUMN {column} {definition}")
        for (vmid,) in connection.execute(
                "SELECT vmid FROM pve_worker_reservations WHERE generation_id IS NULL OR generation_id=''"
        ).fetchall():
            connection.execute("UPDATE pve_worker_reservations SET generation_id=? WHERE vmid=?",
                                (secrets.token_hex(16), vmid))
        connection.execute(
            "CREATE TABLE IF NOT EXISTS pve_probe_operations ("
            "operation_id TEXT PRIMARY KEY CHECK(length(operation_id)=32), "
            "scenario_id TEXT NOT NULL, host_id TEXT NOT NULL, vmid INTEGER NOT NULL, "
            "service_id TEXT NOT NULL, target_name TEXT NOT NULL, job_id TEXT, generation_id TEXT, state TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, exitcode INTEGER, stdout_b64 TEXT, stderr_b64 TEXT)"
        )
        operation_columns = {str(row[1]) for row in connection.execute(
            "PRAGMA table_info(pve_probe_operations)").fetchall()}
        if "job_id" not in operation_columns:
            connection.execute("ALTER TABLE pve_probe_operations ADD COLUMN job_id TEXT")
        if "generation_id" not in operation_columns:
            connection.execute("ALTER TABLE pve_probe_operations ADD COLUMN generation_id TEXT")
        connection.execute(
            "UPDATE pve_probe_operations SET generation_id=(SELECT generation_id "
            "FROM pve_worker_reservations WHERE pve_worker_reservations.vmid=pve_probe_operations.vmid) "
            "WHERE generation_id IS NULL OR generation_id=''"
        )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS pve_one_active_probe_per_worker_v2 "
            "ON pve_probe_operations(vmid) WHERE state IN "
            "('reserved','starting','running','cancel_requested','uncertain')"
        )
        _migrate_singleton_reservation(connection)
        connection.execute(
            "UPDATE pve_probe_operations SET generation_id=(SELECT generation_id "
            "FROM pve_worker_reservations WHERE pve_worker_reservations.vmid=pve_probe_operations.vmid) "
            "WHERE generation_id IS NULL OR generation_id=''"
        )
        # Persist schema upgrades and legacy generation backfills before callers
        # read or act on their values, then hold the lock for the caller's work.
        connection.commit()
        connection.execute("BEGIN EXCLUSIVE")
        yield connection
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        connection.close()


def _migrate_singleton_reservation(connection: sqlite3.Connection) -> None:
    """Move the pre-2026-11-15 single-slot row into the per-VMID table, atomically."""
    legacy = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pve_worker_reservation'"
    ).fetchone()
    if legacy is None:
        return
    rows = connection.execute(
        "SELECT scenario_id, host_id, vmid, state, updated_at FROM pve_worker_reservation"
    ).fetchall()
    for row in rows:
        connection.execute(
            "INSERT INTO pve_worker_reservations(vmid, scenario_id, host_id, state, updated_at) "
            "VALUES(?, ?, ?, ?, ?)", (int(row[2]), row[0], row[1], row[3], row[4]),
        )
        connection.execute("UPDATE pve_worker_reservations SET generation_id=? WHERE vmid=?",
                           (secrets.token_hex(16), int(row[2])))
    connection.execute("DROP TABLE pve_worker_reservation")
    connection.commit()
    connection.execute("BEGIN EXCLUSIVE")


def _reservations(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT scenario_id, host_id, vmid, state, generation_id, provisional_name, clone_upid, "
        "source_metadata_json, recovery_identity_json, delete_upid, delete_intent "
        "FROM pve_worker_reservations ORDER BY vmid"
    ).fetchall()
    return [{"scenario_id": row[0], "host_id": row[1], "vmid": int(row[2]), "state": row[3],
             "generation_id": row[4], "provisional_name": row[5], "clone_upid": row[6],
             "source_metadata_json": row[7], "recovery_identity_json": row[8],
             "delete_upid": row[9], "delete_intent": row[10]}
            for row in rows]


def _reservation_owner(connection: sqlite3.Connection) -> str:
    row = connection.execute("SELECT value FROM pve_backend_meta WHERE key='reservation_owner'").fetchone()
    if row is None or not isinstance(row[0], str) or not _OWNER_TOKEN_RE.fullmatch(row[0]):
        raise ProxmoxBackendError("reservation database owner token is missing or invalid")
    return row[0]


def _reservation(connection: sqlite3.Connection, vmid: int) -> dict[str, Any] | None:
    return next((held for held in _reservations(connection) if held["vmid"] == vmid), None)


def _persist_reservation(connection: sqlite3.Connection, *, scenario_id: str,
                         host_id: str, vmid: int, state: str, provisional_name: str | None = None,
                         clone_upid: str | None = None,
                         source_metadata: Mapping[str, Any] | None = None,
                         recovery_identity: Mapping[str, Any] | None = None,
                         delete_upid: str | None = None,
                         delete_intent: str | None = None) -> None:
    if delete_intent not in {None, "not_requested", "pending"}:
        raise ProxmoxBackendError("invalid durable delete intent")
    source_metadata_json = (json.dumps(dict(source_metadata), sort_keys=True, separators=(",", ":"))
                            if source_metadata is not None else None)
    recovery_identity_json = (json.dumps(dict(recovery_identity), sort_keys=True, separators=(",", ":"))
                              if recovery_identity is not None else None)
    cursor = connection.execute(
        "INSERT INTO pve_worker_reservations(vmid, scenario_id, host_id, state, updated_at,generation_id,"
        "provisional_name,clone_upid,source_metadata_json,recovery_identity_json,delete_upid,delete_intent) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(vmid) DO UPDATE SET "
        "state=excluded.state, updated_at=excluded.updated_at, "
        "provisional_name=COALESCE(excluded.provisional_name,pve_worker_reservations.provisional_name), "
        "clone_upid=COALESCE(excluded.clone_upid,pve_worker_reservations.clone_upid), "
        "source_metadata_json=COALESCE(excluded.source_metadata_json,pve_worker_reservations.source_metadata_json), "
        "recovery_identity_json=COALESCE(excluded.recovery_identity_json,pve_worker_reservations.recovery_identity_json), "
        "delete_upid=COALESCE(excluded.delete_upid,pve_worker_reservations.delete_upid), "
        "delete_intent=COALESCE(excluded.delete_intent,pve_worker_reservations.delete_intent) "
        "WHERE scenario_id=excluded.scenario_id AND host_id=excluded.host_id",
        (vmid, scenario_id, host_id, state, datetime.now(timezone.utc).isoformat(), secrets.token_hex(16),
         provisional_name, clone_upid, source_metadata_json, recovery_identity_json, delete_upid,
         delete_intent),
    )
    if cursor.rowcount != 1:
        raise ProxmoxBackendError("durable worker reservation identity changed; manual reconciliation required")
    connection.commit()
    connection.execute("BEGIN EXCLUSIVE")


def _recovery_identity(scenario_id: str, host_id: str, creation_nonce: str,
                       template_vmid: int = 900000) -> dict[str, Any]:
    return {"scenario_id": scenario_id, "host_id": host_id, "template_vmid": template_vmid,
            "backend_instance": _BACKEND_INSTANCE, "creation_nonce": creation_nonce}


def _reservation_recovery_identity(held: Mapping[str, Any], scenario_id: str,
                                   host_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    raw_identity = held.get("recovery_identity_json")
    raw_source = held.get("source_metadata_json")
    pending_name = held.get("provisional_name")
    try:
        identity = json.loads(raw_identity) if isinstance(raw_identity, str) else None
        source_metadata = json.loads(raw_source) if isinstance(raw_source, str) else None
    except (TypeError, ValueError, json.JSONDecodeError):
        identity, source_metadata = None, None
    nonce = identity.get("creation_nonce") if isinstance(identity, dict) else None
    # A reservation is for a clone of 900000 unless its source metadata names the Kali or Windows template.
    template_vmid = 900000
    if isinstance(source_metadata, dict):
        if source_metadata.get("template_vmid") == pve_access.KALI_TEMPLATE_VMID:
            template_vmid = pve_access.KALI_TEMPLATE_VMID
        elif source_metadata.get("template_vmid") == pve_access.WIN_TEMPLATE_VMID:
            template_vmid = pve_access.WIN_TEMPLATE_VMID
    expected_name = (re.fullmatch(
        rf"cr-pending-{re.escape(_pve_vm_name_id(scenario_id[:16]))}-([a-f0-9]{{12}})", pending_name)
        if isinstance(pending_name, str) else None)
    if (not isinstance(identity, dict) or not isinstance(source_metadata, dict)
            or not isinstance(nonce, str) or not re.fullmatch(r"[a-f0-9]{12}", nonce)
            or not expected_name or expected_name.group(1) != nonce
            or identity != _recovery_identity(scenario_id, host_id, nonce, template_vmid)
            or not re.fullmatch(r"[a-fA-F0-9]{64}", str(source_metadata.get("source_sha256", "")))
            or not isinstance(source_metadata.get("source_commit"), str)
            or not source_metadata.get("source_commit")
            or not isinstance(source_metadata.get("host_id"), str)
            or not source_metadata.get("host_id")):
        raise ProxmoxBackendError(
            "reservation lacks matching scenario, host, template, backend, nonce, or source identity")
    return identity, source_metadata


def _clear_reservation(connection: sqlite3.Connection, *, scenario_id: str,
                       host_id: str, vmid: int) -> None:
    cursor = connection.execute(
        "DELETE FROM pve_worker_reservations WHERE vmid=? AND scenario_id=? AND host_id=?",
        (vmid, scenario_id, host_id),
    )
    if cursor.rowcount != 1:
        raise ProxmoxBackendError("durable worker reservation identity changed; manual reconciliation required")
    connection.commit()
    connection.execute("BEGIN EXCLUSIVE")


def _probe_operation(connection: sqlite3.Connection, operation_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT operation_id, scenario_id, host_id, vmid, service_id, target_name, state, "
        "exitcode, stdout_b64, stderr_b64, job_id, generation_id "
        "FROM pve_probe_operations WHERE operation_id=?",
        (operation_id,),
    ).fetchone()
    if row is None:
        return None
    return {"operation_id": row[0], "scenario_id": row[1], "host_id": row[2], "vmid": int(row[3]),
            "service_id": row[4], "target_name": row[5], "state": row[6], "exitcode": row[7],
            "stdout_b64": row[8], "stderr_b64": row[9], "job_id": row[10],
            "generation_id": row[11]}


def _bind_legacy_probe_job(connection: sqlite3.Connection, *, operation_id: str,
                            scenario_id: str, host_id: str, vmid: int, service_id: str,
                            target_name: str, generation_id: str, job_id: str) -> dict[str, Any]:
    """Bind an older operation row only when its complete pinned identity matches."""
    cursor = connection.execute(
        "UPDATE pve_probe_operations SET job_id=?, updated_at=? "
        "WHERE operation_id=? AND scenario_id=? AND host_id=? AND vmid=? AND service_id=? "
        "AND target_name=? AND generation_id=? AND job_id IS NULL",
        (job_id, datetime.now(timezone.utc).isoformat(), operation_id, scenario_id, host_id,
         vmid, service_id, target_name, generation_id),
    )
    if cursor.rowcount != 1:
        raise ProxmoxBackendError("legacy probe operation cannot be bound to this job identity")
    connection.commit()
    connection.execute("BEGIN EXCLUSIVE")
    operation = _probe_operation(connection, operation_id)
    expected = (scenario_id, host_id, vmid, service_id, target_name, generation_id)
    if (operation is None or (operation["scenario_id"], operation["host_id"], operation["vmid"],
                              operation["service_id"], operation["target_name"],
                              operation.get("generation_id")) != expected
            or operation.get("job_id") != job_id):
        raise ProxmoxBackendError("legacy probe operation job binding could not be confirmed")
    return operation


def _create_probe_operation(connection: sqlite3.Connection, *, operation_id: str,
                            scenario_id: str, host_id: str, vmid: int, service_id: str,
                            target_name: str, generation_id: str, state: str,
                            job_id: str | None = None) -> None:
    try:
        connection.execute(
            "INSERT INTO pve_probe_operations(operation_id,scenario_id,host_id,vmid,service_id,"
            "target_name,job_id,generation_id,state,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (operation_id, scenario_id, host_id, vmid, service_id, target_name, job_id,
             generation_id, state,
             datetime.now(timezone.utc).isoformat()),
        )
    except sqlite3.IntegrityError as exc:
        raise ProxmoxBackendError("probe operation is already registered or another operation is unresolved") from exc
    connection.commit()
    connection.execute("BEGIN EXCLUSIVE")


def _update_probe_operation(connection: sqlite3.Connection, operation_id: str, *, state: str,
                            exitcode: int | None = None, stdout_b64: str | None = None,
                            stderr_b64: str | None = None) -> None:
    cursor = connection.execute(
        "UPDATE pve_probe_operations SET state=?, updated_at=?, exitcode=?, stdout_b64=?, stderr_b64=? "
        "WHERE operation_id=?",
        (state, datetime.now(timezone.utc).isoformat(), exitcode, stdout_b64, stderr_b64, operation_id),
    )
    if cursor.rowcount != 1:
        raise ProxmoxBackendError("durable probe operation identity changed; manual reconciliation required")
    connection.commit()
    connection.execute("BEGIN EXCLUSIVE")


def _active_probe_for_worker(connection: sqlite3.Connection, vmid: int) -> dict[str, Any] | None:
    placeholders = ",".join("?" for _ in _PROBE_ACTIVE_STATES)
    row = connection.execute(
        f"SELECT operation_id,state FROM pve_probe_operations WHERE vmid=? AND state IN ({placeholders}) LIMIT 1",
        (vmid, *_PROBE_ACTIVE_STATES),
    ).fetchone()
    return {"operation_id": row[0], "state": row[1]} if row else None


def _active_probe_operations_for_scenario(connection: sqlite3.Connection,
                                          scenario_id: str) -> list[dict[str, Any]]:
    placeholders = ",".join("?" for _ in _PROBE_ACTIVE_STATES)
    rows = connection.execute(
        "SELECT operation_id,scenario_id,host_id,vmid,service_id,state,job_id,generation_id "
        f"FROM pve_probe_operations WHERE scenario_id=? AND state IN ({placeholders}) "
        "ORDER BY updated_at,operation_id",
        (scenario_id, *_PROBE_ACTIVE_STATES),
    ).fetchall()
    return [{"operation_id": row[0], "scenario_id": row[1], "host_id": row[2],
             "vmid": int(row[3]), "service_id": row[4], "state": row[5], "job_id": row[6],
             "generation_id": row[7]}
            for row in rows]


def _normalize_compose(document: str, scenario_id: str) -> tuple[str, dict[str, Any]]:
    """Remove API-host-only gateway wiring and reject ports/non-internal lab networks."""
    try:
        parsed = yaml.safe_load(document)
    except yaml.YAMLError as exc:
        raise ProxmoxBackendError(f"invalid Compose YAML: {exc}") from None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("services"), dict):
        raise ProxmoxBackendError("Compose must define a services mapping")
    services = parsed["services"]
    services.pop("cr-gateway", None)
    networks = parsed.get("networks", {})
    if not isinstance(networks, dict):
        raise ProxmoxBackendError("Compose networks must be a mapping")
    networks.pop("edge", None)
    for service_name, service in services.items():
        if not isinstance(service, dict):
            raise ProxmoxBackendError(f"Compose service {service_name} must be a mapping")
        service.pop("ports", None)
        attachments = service.get("networks")
        if isinstance(attachments, list):
            service["networks"] = [name for name in attachments if name != "edge"]
        elif isinstance(attachments, dict):
            attachments.pop("edge", None)
        elif attachments is not None:
            raise ProxmoxBackendError(f"Compose service {service_name} has invalid network attachments")
        else:
            raise ProxmoxBackendError(f"Compose service {service_name} must name an internal lab network")
        if service.get("network_mode") or service.get("external_links"):
            raise ProxmoxBackendError(f"Compose service {service_name} uses unsupported host networking")
        if "build" in service:
            build = service["build"]
            name_prefix = f"cr-demo-{scenario_id}-"
            container_name = service.get("container_name")
            host_id = (container_name[len(name_prefix):]
                       if isinstance(container_name, str) and container_name.startswith(name_prefix) else "")
            if (not isinstance(build, dict)
                    or build != {"context": "../../templates/demo-app", "dockerfile": "Dockerfile", "pull": False}
                    or not host_id or not _ID_RE.fullmatch(host_id)
                    or container_name != f"cr-demo-{scenario_id}-{host_id}"
                    or service.get("image") != f"{container_name}:local"):
                raise ProxmoxBackendError(
                    f"Compose service {service_name} has an unsupported build identity or context; "
                    "only the fixed demo-app template with generated scenario/host identity is supported"
                )
            service["build"] = {"context": "./demo-app", "dockerfile": "Dockerfile", "pull": False}
        referenced = set(service.get("networks", [])) if isinstance(service.get("networks"), list) else set(service.get("networks", {}))
        if not referenced or not referenced.issubset(networks):
            raise ProxmoxBackendError(f"Compose service {service_name} has no valid internal network attachment")
    for network_name, network in networks.items():
        if (not isinstance(network, dict) or network.get("internal") is not True
                or network.get("driver") not in (None, "bridge")
                or network.get("driver_opts") != _ISOLATED_BRIDGE_OPTIONS):
            raise ProxmoxBackendError(
                f"Compose network {network_name} must use the default bridge with internal isolated gateway mode"
            )
    parsed["networks"] = networks
    normalized = yaml.safe_dump(parsed, sort_keys=False, allow_unicode=True)
    return normalized, parsed


def _demo_app_files(compose: Mapping[str, Any]) -> dict[str, str]:
    services = compose.get("services", {})
    if not any(isinstance(service, dict) and "build" in service for service in services.values()):
        return {}
    files: dict[str, str] = {}
    for filename in ("Dockerfile", "server.py"):
        source = _DEMO_APP_SOURCE / filename
        try:
            content = source.read_text(encoding="utf-8")
        except OSError as exc:
            raise ProxmoxBackendError(f"fixed demo-app build file is unavailable: {filename}") from exc
        if len(content.encode("utf-8")) > 60_000:
            raise ProxmoxBackendError(f"fixed demo-app build file exceeds the QGA write bound: {filename}")
        files[f"{_DEMO_APP_GUEST}/{filename}"] = content
    return files


class ProxmoxBackend:
    """One disposable worker VM per scenario; no host Docker fallback exists here."""

    def __init__(self, settings: PveSettings | None = None, *, client: PveClient | None = None,
                 access: AccessSettings | None = None, kali: KaliLabSettings | None = None,
                 windows: WindowsTargetSettings | None = None):
        self.settings = settings or PveSettings.from_env()
        self.client = client or PveClient(self.settings)
        # Training (student SSH) settings; None means "read from env on first training use".
        self._access = access
        # kali-lab settings; None means "read from env on first kali-lab use".
        self._kali = kali
        # windows-target settings; None means "read from env on first windows-target use".
        self._windows = windows

    @classmethod
    def from_env(cls) -> "ProxmoxBackend":
        return cls(PveSettings.from_env())

    def _get(self, path: str, *, params: Mapping[str, Any] | None = None) -> Any:
        return _data(self.client.request("GET", path, params=params))

    def _write(self, method: str, path: str, data: Mapping[str, Any] | None = None, purpose: str = "") -> Any:
        result = self.client.request(method, path, data=data, purpose=purpose)
        if self.settings.mode == "dry-run":
            return result
        self._await_operation(result)
        return result

    def _clone_worker(self, vmid: int, pending_name: str,
                      on_task: Any | None = None, *, template_vmid: int = 900000) -> str | None:
        path = f"/api2/json/nodes/pve4-bbf/qemu/{template_vmid}/clone"
        result = self.client.request("POST", path,
                                     data={"newid": vmid, "name": pending_name, "pool": "cr-range", "full": 0},
                                     purpose="clone approved Linux worker template")
        if self.settings.mode == "dry-run":
            return None
        payload = _data(result)
        upid = payload.get("upid") if isinstance(payload, Mapping) else payload
        if not isinstance(upid, str) or not upid.startswith("UPID:"):
            raise PveError("clone response did not contain a valid asynchronous task UPID")
        if on_task is not None:
            on_task(upid)
        self.client.wait_task(upid)
        return upid

    def _owned_write(self, method: str, path: str, data: Mapping[str, Any] | None,
                     scenario_id: str, host_id: str, purpose: str) -> Any:
        result = self.client.request_owned(method, path, scenario_id=scenario_id, host_id=host_id,
                                           backend_instance=_BACKEND_INSTANCE, data=data, purpose=purpose)
        if self.settings.mode != "dry-run":
            self._await_operation(result)
        return result

    def _await_operation(self, result: Any) -> None:
        payload = _data(result)
        if isinstance(payload, str) and payload.startswith("UPID:"):
            self.client.wait_task(payload)
        elif isinstance(payload, Mapping) and payload.get("upid"):
            self.client.wait_task(str(payload["upid"]))

    def bridge_v1_report(self) -> dict[str, Any]:
        """Read-only fail-closed proof that the approved lab bridge has no address/uplink."""
        iface = self.settings.bridge
        try:
            rows = self._get("/api2/json/nodes/pve4-bbf/network")
            if not isinstance(rows, list):
                raise ProxmoxBackendError("node network response is not a list")
            matches = [row for row in rows if isinstance(row, Mapping) and row.get("iface") == iface]
            if len(matches) != 1:
                raise ProxmoxBackendError(f"node network response must contain exactly one {iface} interface")
            row = matches[0]
            errors: list[str] = []
            if row.get("type") != "bridge":
                errors.append("interface is not explicitly a Linux bridge")
            for method_field in ("method", "method6"):
                if row.get(method_field) != "manual":
                    errors.append(f"{method_field} is not explicitly manual")
            # The list endpoint schema exposes bridge_ports. Missing is unknown, not empty.
            if "bridge_ports" not in row:
                errors.append("bridge member-port configuration is missing")
            elif row.get("bridge_ports") != "":
                errors.append("bridge has a configured or unverified member port")
            address_fields = ("address", "netmask", "cidr", "address6", "netmask6", "cidr6",
                              "gateway", "gateway6", "gw", "gw6")
            configured_addresses = {key: row[key] for key in address_fields
                                    if key in row and row[key] not in (None, "")}
            if configured_addresses:
                errors.append("bridge has configured address or gateway fields")
            evidence_fields = ("iface", "type", "active", "exists", "autostart", "method", "method6",
                               "families", "bridge_ports", *address_fields)
            evidence = {key: row[key] for key in evidence_fields if key in row}
            evidence["address_state"] = {
                key: ("not_configured" if key not in row or row[key] in (None, "") else row[key])
                for key in address_fields
            }
            return {"checked": True, "ok": not errors, "iface": iface,
                    "evidence": evidence, "errors": errors}
        except (PveError, ProxmoxBackendError, KeyError, TypeError, ValueError) as exc:
            return {"checked": False, "ok": False, "iface": iface,
                    "evidence": {}, "errors": [str(redact(str(exc)))[:500]]}

    def preflight(self) -> dict[str, Any]:
        """Read-only readiness and capacity report; absence/failure means not ready."""
        report: dict[str, Any] = {"backend": "proxmox", "mode": self.settings.mode, "ok": False, "checks": {},
                                  "placement_target": self.placement_target()}
        try:
            bridge_v1 = self.bridge_v1_report()
            report["checks"]["bridge_v1"] = bridge_v1
            if not bridge_v1.get("checked") or not bridge_v1.get("ok"):
                detail = "; ".join(bridge_v1.get("errors", [])) or "bridge state is unverified"
                raise ProxmoxBackendError(f"V1 isolated bridge check failed: {detail}")
            version = self._get("/api2/json/version")
            report["checks"]["version"] = version
            if str(version.get("version", "")).split(".")[:2] != ["9", "2"]:
                raise ProxmoxBackendError("PVE version is not the approved 9.2.x line")
            node_status = self._get("/api2/json/nodes/pve4-bbf/status")
            pool = self._get("/api2/json/pools/cr-range")
            storage = self._get("/api2/json/nodes/pve4-bbf/storage/local-lvm/status")
            template = self._get("/api2/json/nodes/pve4-bbf/qemu/900000/config")
            template_status = self._get("/api2/json/nodes/pve4-bbf/qemu/900000/status/current")
            pool_members = _pool_vmids(pool.get("members", []))
            tags = set(filter(None, str(template.get("tags", "")).split(";")))
            desc = _description(template.get("description", ""))
            boot_disk = str(template.get("bootdisk", ""))
            if not boot_disk:
                boot_match = re.search(r"(?:^|;)order=([a-z]+\d+)", str(template.get("boot", "")))
                boot_disk = boot_match.group(1) if boot_match else ""
            boot_volume = str(template.get(boot_disk, "")) if boot_disk else ""
            boot_size_gib = _disk_size_gib(boot_volume)
            disk_keys = {key for key in template
                         if re.fullmatch(r"(?:scsi|sata|virtio|ide)\d+|unused\d+|efidisk\d+|tpmstate\d+", key)}
            disks_approved = (disk_keys == {"scsi0", "ide2"}
                              and str(template.get("scsi0", "")).startswith("local-lvm:")
                              and str(template.get("ide2", "")) ==
                              "local-lvm:vm-900000-cloudinit,media=cdrom")
            guest_agent = str(template.get("agent", ""))
            agent_enabled = guest_agent == "1" or "enabled=1" in guest_agent.split(",")
            template_ok = (900000 in pool_members and
                           {"cyberrange", "cr-template", "cr-role-template", "cr-inst-codex-20261115"}.issubset(tags) and
                           bool(re.fullmatch(r"[a-fA-F0-9]{64}", str(desc.get("source_sha256", "")))) and
                           bool(desc.get("source_commit")) and bool(desc.get("host_id")) and
                           str(template.get("template", "0")) == "1" and
                           template_status.get("status") == "stopped" and
                           not any(re.fullmatch(r"net\d+", key) and value for key, value in template.items()) and
                           agent_enabled and bool(boot_disk) and boot_volume.startswith("local-lvm:")
                           and boot_disk == "scsi0" and boot_size_gib == WORKER_DISK_GIB
                           and disks_approved)
            memory_available = int(node_status.get("memory", {}).get("free", 0)) // (1024 * 1024)
            storage_free = int(storage.get("avail", 0))
            pool_memory_allocated = 0
            running_workers = 0
            worker_vmid_count = sum(member >= 900100 for member in pool_members)
            running_pool_vms = 0
            for member_vmid in sorted(pool_members):
                if member_vmid in PROTECTED_VMIDS or not 900000 <= member_vmid <= 900999:
                    raise ProxmoxBackendError("cr-range contains a VM outside the approved product VMID range")
                member_config = template if member_vmid == 900000 else self._get(
                    f"/api2/json/nodes/pve4-bbf/qemu/{member_vmid}/config")
                pool_memory_allocated += int(member_config.get("memory", 0))
                if member_vmid >= 900100:
                    member_status = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{member_vmid}/status/current")
                    if member_status.get("status") == "running":
                        running_pool_vms += 1
                        member_tags = set(filter(None, str(member_config.get("tags", "")).split(";")))
                        if "cr-role-worker" in member_tags:
                            running_workers += 1
            pool_memory_available = max(0, self.settings.pool_memory_mib - pool_memory_allocated)
            report["checks"].update(pool_members=sorted(pool_members), template_owned=template_ok,
                                    template_status=template_status.get("status"), template_bootdisk=boot_disk,
                                    template_boot_size_gib=boot_size_gib,
                                    template_disk_keys=sorted(disk_keys), template_disks_approved=disks_approved,
                                    template_agent_enabled=agent_enabled,
                                    template_source={key: desc[key] for key in ("source_sha256", "source_commit", "host_id")
                                                     if key in desc},
                                    node_memory_free_mib=memory_available,
                                    pool_memory_allocated_mib=pool_memory_allocated,
                                    pool_memory_available_mib=pool_memory_available,
                                    running_pool_vms=running_pool_vms, running_workers=running_workers,
                                    worker_vmid_count=worker_vmid_count,
                                    datastore_free_bytes=storage_free)
            if not template_ok:
                raise ProxmoxBackendError("worker template 900000 failed pool/owner/tag verification")
            if memory_available < self.settings.reserved_memory_mib + WORKER_MEMORY_MIB:
                raise ProxmoxBackendError("insufficient node memory; notify product owner, no existing VM will be stopped")
            if pool_memory_available < WORKER_MEMORY_MIB:
                raise ProxmoxBackendError("cr-range memory budget is exhausted; notify product owner")
            if worker_vmid_count >= MAX_WORKER_VMS or running_pool_vms >= MAX_WORKER_VMS:
                raise ProxmoxBackendError("cr-range runtime VM quota is exhausted")
            if storage_free < (self.settings.datastore_reserve_gib + WORKER_DISK_GIB) * 1024**3:
                raise ProxmoxBackendError("insufficient local-lvm space; notify product owner")
            report.update(ok=True, state="ready")
        except (PveError, ProxmoxBackendError, KeyError, TypeError, ValueError) as exc:
            report.update(state="unavailable", error=str(redact(str(exc))))
        return report

    def placement_target(self) -> dict[str, Any]:
        """Configured PVE resource path and worker size; facility/rack locations are not modeled."""
        return {"provider": "Proxmox VE", "node": self.settings.node, "pool": self.settings.pool,
                "template_vmid": self.settings.template_vmid, "worker_vmid_range": "900100–900999",
                "worker_vcpus": WORKER_VCPUS, "worker_memory_mib": WORKER_MEMORY_MIB,
                "worker_disk_gib": WORKER_DISK_GIB}

    def plan(self, scenario_id: str, compose_yaml: str, *, compose_sha256: str | None = None,
             attach_lab_network: bool = False) -> dict[str, Any]:
        """Read-only dry plan; no compose content or credential is returned."""
        scenario_id = _safe_id(scenario_id, "scenario id")
        if attach_lab_network:
            raise ProxmoxBackendError("PVE workers are zero-NIC; attach_lab_network is unsupported")
        source_digest = hashlib.sha256(compose_yaml.encode()).hexdigest()
        if compose_sha256 and not secrets.compare_digest(source_digest, compose_sha256):
            raise ProxmoxBackendError("source Compose digest mismatch")
        compose_yaml, parsed_compose = _normalize_compose(compose_yaml, scenario_id)
        demo_files = _demo_app_files(parsed_compose)
        digest = hashlib.sha256(compose_yaml.encode()).hexdigest()
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ProxmoxBackendError("invalid Compose digest")
        candidate = self._next_vmid()
        return {"backend": "proxmox", "scenario_id": scenario_id, "mode": self.settings.mode,
                "vmid": candidate, "compose_sha256": digest,
                "planned_calls": [
                    {"method": "GET", "path": "/cluster/nextid?vmid=<candidate>", "purpose": "collision check"},
                    {"method": "POST", "path": f"/nodes/{self.settings.node}/qemu/{self.settings.template_vmid}/clone", "newid": candidate},
                    {"method": "POST", "path": f"/nodes/{self.settings.node}/qemu/{candidate}/status/start"},
                    {"method": "POST", "path": f"/nodes/{self.settings.node}/qemu/{candidate}/agent/file-write", "purpose": "write compose and ephemeral environment into guest"},
                    {"method": "POST", "path": f"/nodes/{self.settings.node}/qemu/{candidate}/agent/exec", "purpose": "docker compose up --wait inside guest"},
                ] + ([{"method": "POST", "path": f"/nodes/{self.settings.node}/qemu/<candidate>/agent/file-write",
                       "guest_file": path} for path in sorted({*demo_files, _COMPOSE_ENV_GUEST,
                                                                PROBE_SUPERVISOR_PATH})]),
                "attach_lab_network": False, "writes_sent": False}

    def up(self, scenario_id: str, compose_yaml: str, *, host_id: str = "worker",
           attach_lab_network: bool = False, compose_sha256: str | None = None,
           deploy_mode: str = "analysis",
           target_ports: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        if deploy_mode not in DEPLOY_MODES:
            raise ProxmoxBackendError("deploy_mode must be 'analysis', 'training' or 'kali-lab'")
        if deploy_mode == pve_access.KALI_LAB_MODE:
            if attach_lab_network:
                raise ProxmoxBackendError("attach_lab_network is unsupported")
            with _placement_lock(self.settings.reservation_db) as reservation_db:
                return self._up_kali_locked(scenario_id, compose_yaml, host_id=host_id,
                                            compose_sha256=compose_sha256, target_ports=target_ports,
                                            reservation_db=reservation_db)
        if target_ports is not None:
            raise ProxmoxBackendError("target_ports is only valid in kali-lab mode")
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            return self._up_locked(scenario_id, compose_yaml, host_id=host_id,
                                   attach_lab_network=attach_lab_network, compose_sha256=compose_sha256,
                                   reservation_db=reservation_db, training=deploy_mode == "training")

    def _up_locked(self, scenario_id: str, compose_yaml: str, *, host_id: str,
           attach_lab_network: bool = False, compose_sha256: str | None = None,
           reservation_db: sqlite3.Connection, training: bool = False) -> dict[str, Any]:
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        if attach_lab_network:
            raise ProxmoxBackendError("PVE workers are zero-NIC; attach_lab_network is unsupported")
        access = self._training_settings() if training else None
        held_reservations = _reservations(reservation_db) if self.settings.mode == "live" else []
        if any(held["state"] != "active" for held in held_reservations):
            return {"ok": False, "state": "reservation_conflict",
                    "error": "a durable worker reservation is not active; manual reconciliation is required"}
        if any(held["scenario_id"] == scenario_id and held["host_id"] == host_id for held in held_reservations):
            return {"ok": False, "state": "reservation_conflict",
                    "error": "this scenario host already holds a durable worker reservation"}
        if len(held_reservations) >= MAX_WORKER_VMS:
            return {"ok": False, "state": "reservation_conflict",
                    "error": "the approved worker VM limit is fully reserved"}
        if not isinstance(compose_yaml, str) or not compose_yaml:
            raise ProxmoxBackendError("Compose document is empty")
        source_digest = hashlib.sha256(compose_yaml.encode()).hexdigest()
        if compose_sha256 and not secrets.compare_digest(source_digest, compose_sha256):
            raise ProxmoxBackendError("source Compose digest mismatch")
        compose_yaml, parsed_compose = _normalize_compose(compose_yaml, scenario_id)
        demo_files = _demo_app_files(parsed_compose)
        if access is not None:
            # Validate the training topology against a placeholder pool address before any write.
            try:
                pve_access.training_compose(parsed_compose, scenario_id, access, access.pool()[0])
            except AccessError as exc:
                raise ProxmoxBackendError(str(exc)) from None
        if len(compose_yaml.encode()) > 60_000:
            raise ProxmoxBackendError("normalized Compose document exceeds the PVE guest-agent 60 KB write bound")
        digest = hashlib.sha256(compose_yaml.encode()).hexdigest()
        ready = self.preflight()
        if not ready["ok"]:
            return {"ok": False, "state": "preflight_failed", "preflight": ready}
        if access is not None:
            training_ready = self.training_preflight()
            if not training_ready["ok"]:
                return {"ok": False, "state": "preflight_failed", "preflight": ready,
                        "training_preflight": training_ready}
        if access is None:
            vmid = self._next_vmid()
        else:
            leased_vmids = {lease["vmid"] for lease in pve_access.leases(reservation_db)}
            vmid = self._next_vmid(exclude=leased_vmids)
            if vmid in leased_vmids:
                # Another (possibly unconfirmed-revoked) worker's lease: never released from here.
                return {"ok": False, "state": "reservation_conflict", "vmid": vmid,
                        "error": "candidate VMID still holds an access lease awaiting bastion confirmation"}
        if any(held["vmid"] == vmid for held in held_reservations):
            raise ProxmoxBackendError("candidate VMID already holds a durable reservation; manual reconciliation required")
        bridge_v1_before = self.bridge_v1_report()
        if not bridge_v1_before.get("checked") or not bridge_v1_before.get("ok"):
            detail = "; ".join(bridge_v1_before.get("errors", [])) or "bridge state is unverified"
            return {"ok": False, "state": "preflight_failed",
                    "error": f"V1 isolated bridge check failed immediately before deployment: {detail}",
                    "bridge_v1": {"before": bridge_v1_before}}
        reservation_written = self.settings.mode == "live"
        nonce = secrets.token_hex(6)
        pending_name = f"cr-pending-{_pve_vm_name_id(scenario_id[:16])}-{nonce}"
        source_metadata = ready["checks"].get("template_source", {})
        generation_id = None
        if reservation_written:
            # Commit exact provisional identity before sending the asynchronous clone POST.
            _persist_reservation(reservation_db, scenario_id=scenario_id, host_id=host_id,
                                 vmid=vmid, state="clone_requested", provisional_name=pending_name,
                                 source_metadata=source_metadata,
                                 recovery_identity=_recovery_identity(scenario_id, host_id, nonce),
                                 delete_intent="not_requested")
            generation_id = _reservation(reservation_db, vmid)["generation_id"]
        lease: dict[str, Any] | None = None
        lease_created = False
        student_key: pve_access.StudentKey | None = None
        bastion_published = False
        description_fields: dict[str, Any] = {}
        if access is not None:
            try:
                student_key = pve_access.generate_student_key(f"cr-lab-{vmid}")
                if reservation_written:
                    lease = pve_access.allocate_lease(reservation_db, access, vmid=vmid, scenario_id=scenario_id,
                                                      host_id=host_id, key=student_key,
                                                      farm_used=self._farm_used_access_ips(access))
                    lease_created = True
                else:
                    lease = {"vmid": vmid, "ip": access.pool()[0], "state": "planned",
                             "expires_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat()}
                compose_yaml, parsed_compose = pve_access.training_compose(parsed_compose, scenario_id,
                                                                           access, lease["ip"])
            except (AccessError, PveError, ProxmoxBackendError) as exc:
                if reservation_written:
                    _clear_reservation(reservation_db, scenario_id=scenario_id, host_id=host_id, vmid=vmid)
                    if lease_created:   # only ever the lease THIS call created
                        self._release_lease(reservation_db, vmid, bastion_published=False)
                return {"ok": False, "state": "failed", "vmid": vmid, "error": str(redact(str(exc)))}
            if len(compose_yaml.encode()) > 60_000:
                raise ProxmoxBackendError("normalized Compose document exceeds the PVE guest-agent 60 KB write bound")
            digest = hashlib.sha256(compose_yaml.encode()).hexdigest()
            description_fields = {"deploy_mode": "training", "access_ip": lease["ip"]}
        description = json.dumps({"created_by": OWNER, "scenario_id": scenario_id, "host_id": host_id,
                                  "created_at": datetime.now(timezone.utc).isoformat(), "template": 900000,
                                  "compose_sha256": digest, "backend_instance": _BACKEND_INSTANCE, "role": "worker",
                                  "creation_nonce": nonce,
                                  "reservation_owner": _reservation_owner(reservation_db),
                                  **description_fields},
                                 sort_keys=True, separators=(",", ":"))
        vmname = f"cr-{_pve_vm_name_id(scenario_id[:20])}-worker"
        result: dict[str, Any] = {"ok": False, "vmid": vmid, "scenario_id": scenario_id,
                                  "generation_id": generation_id, "state": "creating"}
        ownership_configured = False
        clone_completed = False
        try:
            def record_clone_task(upid: str) -> None:
                if not reservation_written:
                    return
                try:
                    _persist_reservation(reservation_db, scenario_id=scenario_id, host_id=host_id,
                                         vmid=vmid, state="cloning", provisional_name=pending_name,
                                         clone_upid=upid, source_metadata=source_metadata)
                except (sqlite3.Error, ProxmoxBackendError):
                    raise ProxmoxBackendError(
                        "PVE clone task identity could not be persisted; reservation retained for manual reconciliation"
                    ) from None

            self._clone_worker(vmid, pending_name, on_task=record_clone_task)
            clone_completed = True
            if reservation_written:
                _persist_reservation(reservation_db, scenario_id=scenario_id, host_id=host_id,
                                     vmid=vmid, state="clone_complete")
            self.client.configure_creating_clone(vmid, pending_name=pending_name,
                                                 source_metadata=source_metadata,
                                                 creation_nonce=nonce,
                                                 data={"name": vmname, "cores": WORKER_VCPUS, "memory": WORKER_MEMORY_MIB,
                                                       "tags": f"cyberrange;cr-scn-{_pve_vm_name_id(scenario_id[:20])};cr-role-worker;cr-inst-{_BACKEND_INSTANCE}",
                                                       "description": description})
            ownership_configured = True
            if access is not None:
                self._configure_training_network(vmid, scenario_id, host_id, access, lease["ip"])
            if self.settings.mode == "dry-run":
                planned = {"ok": True, "state": "planned", "vmid": vmid, "scenario_id": scenario_id,
                           "compose_sha256": digest, "writes_sent": False, "plan": redact(self.client.records)}
                if access is not None:
                    planned["deploy_mode"] = "training"
                    planned["access"] = {"access_ip": lease["ip"]}
                return planned
            self._assert_owned(vmid, scenario_id, host_id)
            self._owned_write("POST", f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/start", {},
                              scenario_id, host_id, "start owned worker VM")
            self._wait_qga(vmid, scenario_id, host_id)
            if access is not None:
                # Guest filter goes up before any container (and so the jump port) exists.
                self._guest_write(vmid, pve_access.JUMP_KEYS_GUEST,
                                  pve_access.render_jump_authorized_keys(student_key.public_key,
                                                                         lease["expires_at"], vmid),
                                  scenario_id, host_id)
                self._apply_guest_nft(vmid, scenario_id, host_id, lease["ip"])
            self._guest_write(vmid, "/opt/cr-runtime/docker-compose.yml", compose_yaml, scenario_id, host_id)
            generated_secret = secrets.token_urlsafe(24)
            compose_env = ("CR_BIND_IP=127.0.0.1\nCR_PG_AUTH_METHOD=trust\n"
                           f"CR_PG_PASSWORD={generated_secret}\nCR_DB_PASSWORD={generated_secret}\n")
            self._guest_write(vmid, _COMPOSE_ENV_GUEST, compose_env, scenario_id, host_id)
            chmod_result = self._guest_exec(
                vmid, ["/usr/bin/chmod", "0600", _COMPOSE_ENV_GUEST],
                scenario_id=scenario_id, host_id=host_id, timeout=20)
            if int(chmod_result.get("exitcode", 1)) != 0:
                raise ProxmoxBackendError("could not restrict permissions on the worker Compose environment file")
            for guest_path, content in demo_files.items():
                self._guest_write(vmid, guest_path, content, scenario_id, host_id)
            self._guest_write(vmid, PROBE_SUPERVISOR_PATH, PROBE_SUPERVISOR_SCRIPT,
                              scenario_id, host_id)
            supervisor_permissions = self._guest_exec(
                vmid, ["/usr/bin/chmod", "0700", PROBE_SUPERVISOR_PATH],
                scenario_id=scenario_id, host_id=host_id, timeout=20)
            if int(supervisor_permissions.get("exitcode", 1)) != 0:
                raise ProxmoxBackendError("could not restrict permissions on the probe supervisor")
            command = _compose_command(scenario_id, "up", "--detach", "--pull", "never",
                                       "--wait", "--wait-timeout", "240")
            exec_result = self._guest_exec(vmid, command, scenario_id=scenario_id, host_id=host_id, timeout=900)
            if int(exec_result.get("exitcode", 1)) != 0:
                code = _safe_guest_diagnostic(exec_result.get("exitcode", 1), (generated_secret,))
                detail = _safe_guest_diagnostic(exec_result.get("stderr") or exec_result.get("stdout"),
                                                 (generated_secret,))
                message = f"guest docker compose up failed (exit code {code})"
                if detail:
                    message += f": {detail}"
                raise ProxmoxBackendError(message)
            isolation = self.isolation_report(scenario_id, vmid=vmid, host_id=host_id,
                                              reservation_db=reservation_db)
            if not isolation.get("checked") or not isolation.get("isolated"):
                raise ProxmoxBackendError("worker isolation verification failed; deployment rejected")
            self._owned_write("POST", f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/snapshot",
                              {"snapname": "deployed", "description": f"compose_sha256={digest}"},
                              scenario_id, host_id, "record deployed reset point")
            containers = self._compose_ps(vmid, scenario_id, host_id)
            self._require_healthy_compose(containers, set(parsed_compose["services"]))
            bridge_v1_after = self.bridge_v1_report()
            result["bridge_v1"] = {"preflight": ready["checks"].get("bridge_v1"),
                                   "before": bridge_v1_before, "after": bridge_v1_after}
            if not bridge_v1_after.get("checked") or not bridge_v1_after.get("ok"):
                detail = "; ".join(bridge_v1_after.get("errors", [])) or "bridge state is unverified"
                raise ProxmoxBackendError(f"V1 isolated bridge check failed after deployment: {detail}")
            if access is not None:
                bastion_published = True   # from here on the bastion may hold the key
                self._sync_bastion(reservation_db, access)
                result.update(deploy_mode="training", access={
                    "access_ip": lease["ip"], "ssh_port": pve_access.ACCESS_SSH_PORT,
                    "user": pve_access.JUMP_USER, "key_fingerprint": student_key.fingerprint,
                    "expires_at": lease["expires_at"],
                    # Returned exactly once; never persisted by the backend.
                    "private_key": student_key.private_key})
            result.update(ok=True, state="running", compose_sha256=digest, isolation=isolation,
                          containers=containers)
            if reservation_written:
                try:
                    _persist_reservation(reservation_db, scenario_id=scenario_id, host_id=host_id,
                                         vmid=vmid, state="active")
                except (sqlite3.Error, ProxmoxBackendError) as exc:
                    # The worker is already running. Preserve the durable creating row (or
                    # the possibly committed active row) and make a best-effort transition
                    # to reconcile; never report success or delete a live worker just because
                    # the final reservation write had an uncertain outcome.
                    result.update(ok=False, state="failed",
                                  error=f"could not persist active worker reservation ({type(exc).__name__}); "
                                        "worker retained for reconciliation")
                    try:
                        _persist_reservation(reservation_db, scenario_id=scenario_id,
                                             host_id=host_id, vmid=vmid, state="reconcile")
                        result["reservation_state"] = "reconcile"
                    except (sqlite3.Error, ProxmoxBackendError):
                        result["reservation_state"] = "unconfirmed"
                    result["recoverable_orphan"] = {
                        "vmid": vmid, "scenario_id": scenario_id, "host_id": host_id,
                        "state": "requires_manual_reconciliation",
                    }
                    return result
            return result
        except (PveError, ProxmoxBackendError) as exc:
            result.update(ok=False, state="failed", error=str(redact(str(exc))))
            # Clean only if all three live ownership checks still pass.
            try:
                if ownership_configured:
                    if reservation_written:
                        _persist_reservation(reservation_db, scenario_id=scenario_id,
                                             host_id=host_id, vmid=vmid, state="deleting")

                    def record_owned_delete_task(upid: str) -> None:
                        if reservation_written:
                            _persist_reservation(reservation_db, scenario_id=scenario_id,
                                                 host_id=host_id, vmid=vmid, state="deleting",
                                                 delete_upid=upid)

                    def record_owned_delete_intent() -> None:
                        if reservation_written:
                            _persist_reservation(reservation_db, scenario_id=scenario_id,
                                                 host_id=host_id, vmid=vmid, state="deleting",
                                                 delete_intent="pending")

                    self._shutdown_and_destroy_owned(vmid, scenario_id, host_id,
                                                     creation_nonce=nonce,
                                                     on_delete_intent=record_owned_delete_intent,
                                                     on_delete_task=record_owned_delete_task)
                    result["cleanup"] = "removed newly created owned VM"
                    if reservation_written:
                        _clear_reservation(reservation_db, scenario_id=scenario_id,
                                           host_id=host_id, vmid=vmid)
                else:
                    clone_record = next((entry for entry in reversed(self.client.records)
                                         if entry.get("method") == "POST" and entry.get("path", "").endswith("/qemu/900000/clone")), None)
                    if self.settings.mode != "live" or clone_record is None:
                        result["cleanup"] = "clone write was not sent"
                        if reservation_written:
                            _clear_reservation(reservation_db, scenario_id=scenario_id,
                                               host_id=host_id, vmid=vmid)
                    else:
                        clone_rejected = bool(clone_record and clone_record.get("http_status") == 400)
                        if clone_rejected:
                            result["cleanup"] = "PVE rejected clone before creating a task"
                            if reservation_written:
                                _clear_reservation(reservation_db, scenario_id=scenario_id,
                                                   host_id=host_id, vmid=vmid)
                        elif not clone_completed:
                            # A timeout, missing/uncaptured UPID, or nonterminal task is
                            # ambiguous. Do not infer ownership from a pending VM name and
                            # do not issue DELETE until recovery can prove the exact task.
                            result["cleanup"] = "clone outcome is uncertain; reservation retained for manual reconciliation"
                            result["clone_result_uncertain"] = True
                            if reservation_written:
                                try:
                                    _persist_reservation(reservation_db, scenario_id=scenario_id,
                                                         host_id=host_id, vmid=vmid, state="reconcile")
                                except sqlite3.Error:
                                    pass
                            result["recoverable_orphan"] = {
                                "vmid": vmid, "scenario_id": scenario_id, "host_id": host_id,
                                "pending_name": pending_name, "state": "requires_manual_reconciliation",
                            }
                        else:
                            if reservation_written:
                                _persist_reservation(reservation_db, scenario_id=scenario_id,
                                                     host_id=host_id, vmid=vmid, state="deleting",
                                                     delete_intent="pending")
                            cleanup = self.client.delete_creating_clone(vmid, pending_name=pending_name,
                                                                        source_metadata=source_metadata,
                                                                        creation_nonce=nonce)
                            if isinstance(cleanup, Mapping) and cleanup.get("absent"):
                                raise ProxmoxBackendError(
                                    "completed clone is not proven in cr-range; reservation retained for reconciliation")

                            def record_provisional_delete_task(upid: str) -> None:
                                if reservation_written:
                                    _persist_reservation(reservation_db, scenario_id=scenario_id,
                                                         host_id=host_id, vmid=vmid, state="deleting",
                                                 delete_upid=upid, delete_intent="pending")

                            self._await_delete_task(cleanup, vmid,
                                                    on_upid=record_provisional_delete_task)
                            result["cleanup"] = "removed exact provisional clone after completed task"
                            if reservation_written:
                                _clear_reservation(reservation_db, scenario_id=scenario_id,
                                                   host_id=host_id, vmid=vmid)
            except (PveError, ProxmoxBackendError) as cleanup_exc:
                if reservation_written:
                    try:
                        _persist_reservation(reservation_db, scenario_id=scenario_id,
                                             host_id=host_id, vmid=vmid, state="reconcile")
                    except sqlite3.Error:
                        pass
                result["cleanup"] = f"refused or failed: {redact(str(cleanup_exc))}"
                result["recoverable_orphan"] = {"vmid": vmid, "scenario_id": scenario_id,
                                                 "host_id": host_id, "pending_name": pending_name,
                                                 "state": "requires_manual_reconciliation"}
            if access is not None and reservation_written and lease_created:
                result["access_revocation"] = self._release_lease(reservation_db, vmid,
                                                                  bastion_published=bastion_published,
                                                                  access=access)
            return result

    def status(self, scenario_id: str, *, vmid: int, host_id: str = "worker") -> dict[str, Any]:
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        config = self._assert_owned(vmid, scenario_id, host_id)
        status = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/current")
        nic_fields = sorted(key for key, value in config.items()
                            if re.fullmatch(r"net\d+", str(key)) and value)
        placement = {**self.placement_target(), "worker_vm": {
            "vmid": vmid, "name": config.get("name"), "state": status.get("status", "unknown"),
            "vcpus": int(config.get("cores", WORKER_VCPUS)),
            "memory_mib": int(config.get("memory", WORKER_MEMORY_MIB)),
            "disk_gib": _disk_size_gib(str(config.get("scsi0", ""))),
            "nic_count": len(nic_fields), "nic_fields": nic_fields,
        }}
        if status.get("status") != "running":
            return {"backend": "proxmox", "scenario_id": scenario_id, "vmid": vmid,
                    "placement": placement,
                    "state": status.get("status", "unknown"), "qmpstatus": status.get("qmpstatus"),
                    "compose": {"returncode": 127, "exitcode": 127, "stdout": "",
                                "stderr": "worker VM is not running; guest Compose status unavailable"}}
        qga = self._guest_exec(vmid, _compose_command(scenario_id, "ps", "--format", "json"),
                               scenario_id=scenario_id, host_id=host_id, timeout=60)
        return {"backend": "proxmox", "scenario_id": scenario_id, "vmid": vmid, "placement": placement,
                "state": status.get("status", "unknown"), "qmpstatus": status.get("qmpstatus"),
                "compose": qga}

    def reset(self, scenario_id: str, *, vmid: int, host_id: str = "worker") -> dict[str, Any]:
        """Rollback only to this reservation's deployed snapshot and re-prove isolation."""
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            held = _reservation(reservation_db, vmid)
            if (held is None or held["scenario_id"] != scenario_id or held["host_id"] != host_id
                    or held["vmid"] != vmid or held["state"] != "active"):
                raise ProxmoxBackendError("matching active durable worker reservation is required for reset")
            active_probe = _active_probe_for_worker(reservation_db, vmid)
            if active_probe:
                raise ProxmoxBackendError(
                    f"worker reset is blocked by {active_probe['state']} probe operation {active_probe['operation_id']}"
                )
            config = self._assert_owned(vmid, scenario_id, host_id)
            training_ip = self._training_reset_gate(reservation_db, config, vmid)
            if training_ip is None and any(re.fullmatch(r"net\d+", str(key)) and value for key, value in config.items()):
                raise ProxmoxBackendError("refusing reset because the worker is not zero-NIC")
            expected_digest = _description(config.get("description", "")).get("compose_sha256")
            if not isinstance(expected_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_digest):
                raise ProxmoxBackendError("owned worker has no valid deployed Compose digest")
            snapshot_path = f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/snapshot"
            snapshots = _data(self.client.request("GET", snapshot_path, purpose="verify deployed reset snapshot"))
            if not isinstance(snapshots, list) or not any(
                    isinstance(item, Mapping) and item.get("name") == "deployed" for item in snapshots):
                raise ProxmoxBackendError("approved deployed snapshot is missing")
            snapshot = _data(self.client.request(
                "GET", f"{snapshot_path}/deployed/config", purpose="verify deployed snapshot identity"))
            snapshot_description = str(snapshot.get("description", "")) if isinstance(snapshot, Mapping) else ""
            if snapshot_description != f"compose_sha256={expected_digest}":
                raise ProxmoxBackendError("deployed snapshot Compose digest does not match this worker")

            state = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/current")
            if state.get("status") == "running":
                self._owned_write("POST", f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/shutdown", {},
                                  scenario_id, host_id, "stop owned worker before reset")
                self._wait_stopped(vmid)
            elif state.get("status") != "stopped":
                raise ProxmoxBackendError("worker state is not safe for reset")
            self._assert_owned(vmid, scenario_id, host_id)
            self._owned_write("POST", f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/snapshot/deployed/rollback", {},
                              scenario_id, host_id, "rollback owned worker to approved deployed snapshot")
            self._assert_owned(vmid, scenario_id, host_id)
            self._owned_write("POST", f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/start", {},
                              scenario_id, host_id, "start reset owned worker")
            self._wait_qga(vmid, scenario_id, host_id)
            if training_ip is not None:
                # nftables state is not part of the disk snapshot; restore the guest filter first.
                self._apply_guest_nft(vmid, scenario_id, host_id, training_ip)
            isolation = self.isolation_report(scenario_id, vmid=vmid, host_id=host_id,
                                              reservation_db=reservation_db)
            if not isolation.get("checked") or not isolation.get("isolated"):
                raise ProxmoxBackendError("worker isolation could not be confirmed after reset; reservation retained")
            compose_start = self._guest_exec(
                vmid, _compose_command(scenario_id, "up", "--detach", "--pull", "never",
                                       "--wait", "--wait-timeout", "240"),
                scenario_id=scenario_id, host_id=host_id, timeout=900)
            if int(compose_start.get("exitcode", 1)) != 0:
                detail = _safe_guest_diagnostic(compose_start.get("stderr") or compose_start.get("stdout"))
                message = f"worker Compose services could not be restored after reset (exit code {compose_start.get('exitcode', 1)})"
                if detail:
                    message += f": {detail}"
                raise ProxmoxBackendError(message)
            isolation = self.isolation_report(scenario_id, vmid=vmid, host_id=host_id,
                                              reservation_db=reservation_db)
            if not isolation.get("checked") or not isolation.get("isolated"):
                raise ProxmoxBackendError("worker isolation could not be confirmed after restoring services; reservation retained")
            compose = self._compose_ps(vmid, scenario_id, host_id)
            self._require_healthy_compose(compose)
            return {"backend": "proxmox", "scenario_id": scenario_id, "vmid": vmid,
                    "state": "running", "ok": True, "compose_sha256": expected_digest,
                    "isolation": isolation, "containers": compose}

    @staticmethod
    def _require_healthy_compose(result: Mapping[str, Any],
                                 expected_services: set[str] | None = None) -> None:
        """Require successful Compose JSON/JSONL status and optionally every planned service."""
        exitcode = result.get("exitcode")
        if isinstance(exitcode, bool) or not isinstance(exitcode, int) or exitcode != 0:
            raise ProxmoxBackendError("worker Compose status could not be confirmed")
        output = result.get("stdout")
        if not isinstance(output, str) or not output.strip():
            raise ProxmoxBackendError("worker Compose status returned no containers")
        try:
            decoded = json.loads(output)
        except json.JSONDecodeError:
            # Compose 5.7 emits one JSON object per line for `ps --format json`.
            rows = []
            try:
                for line in output.splitlines():
                    if line.strip():
                        rows.append(json.loads(line))
            except json.JSONDecodeError:
                raise ProxmoxBackendError("worker Compose status returned invalid JSONL") from None
        else:
            rows = decoded if isinstance(decoded, list) else [decoded]
        if not rows or any(not isinstance(row, Mapping) for row in rows):
            raise ProxmoxBackendError("worker Compose status returned no valid container records")
        observed_services: set[str] = set()
        for row in rows:
            service = row.get("Service")
            state = str(row.get("State") or "").strip().lower()
            health = str(row.get("Health") or "").strip().lower()
            if not isinstance(service, str) or not service:
                raise ProxmoxBackendError("worker Compose status omitted a service identity")
            observed_services.add(service)
            if state != "running" or health not in {"", "healthy"}:
                raise ProxmoxBackendError("one or more worker Compose services are not healthy")
        if expected_services is not None and not expected_services.issubset(observed_services):
            raise ProxmoxBackendError("worker Compose status omitted one or more planned services")

    def isolation_report(self, scenario_id: str, *, vmid: int, host_id: str,
                         reservation_db: sqlite3.Connection | None = None) -> dict[str, Any]:
        """Fail-closed isolation evidence from PVE config and the owned guest's Docker networks."""
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        report: dict[str, Any] = {"isolated": False, "checked": False,
                                  "evidence": {"backend": "proxmox", "vmid": vmid}, "details": []}
        try:
            config = self._assert_owned(vmid, scenario_id, host_id)
            if _description(config.get("description", "")).get("deploy_mode") == pve_access.KALI_LAB_MODE:
                return self._kali_isolation_report(scenario_id, vmid=vmid, host_id=host_id,
                                                   config=config, reservation_db=reservation_db)
            if _description(config.get("description", "")).get("deploy_mode") == pve_access.WIN_TARGET_MODE:
                return self._windows_isolation_report(scenario_id, vmid=vmid, host_id=host_id, config=config)
            if "deploy_mode" in _description(config.get("description", "")):
                # Only a worker this backend created in training mode carries the marker; it is
                # judged by the stricter training topology, never by relaxing the analysis rules.
                return self._training_isolation_report(scenario_id, vmid=vmid, host_id=host_id,
                                                       config=config, reservation_db=reservation_db)
            nic_fields = {key: value for key, value in config.items()
                          if re.fullmatch(r"net\d+", str(key)) and value}
            report["evidence"]["vm_has_nic"] = bool(nic_fields)
            report["evidence"]["vm_nics"] = sorted(nic_fields)
            if nic_fields:
                report["checked"] = True
                report["details"].append("worker VM has a configured NIC")
                return report
            status = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/current")
            report["evidence"]["vm_state"] = status.get("status", "unknown")
            if status.get("status") != "running":
                report["details"].append("guest Docker network isolation could not be checked while VM is stopped")
                return report
            compose_config = self._guest_exec(
                vmid, _compose_command(scenario_id, "config", "--format", "json"),
                scenario_id=scenario_id, host_id=host_id, timeout=60)
            if int(compose_config.get("exitcode", 1)) != 0:
                report["details"].append("guest Compose network configuration could not be read")
                return report
            try:
                compose_document = json.loads(compose_config.get("stdout", ""))
                configured_networks = compose_document.get("networks", {})
            except (TypeError, ValueError, AttributeError):
                configured_networks = {}
            if not isinstance(configured_networks, dict) or not configured_networks:
                report["details"].append("scenario Compose has no verifiable lab networks")
                return report
            expected_prefix = _project_name(scenario_id) + "-"
            expected_networks: list[str] = []
            for network_config in configured_networks.values():
                if not isinstance(network_config, dict):
                    report["details"].append("scenario Compose network definition is invalid")
                    return report
                name = network_config.get("name")
                if (not isinstance(name, str) or not name.startswith(expected_prefix)
                        or network_config.get("internal") is not True
                        or network_config.get("driver") not in (None, "bridge")
                        or network_config.get("driver_opts") != _ISOLATED_BRIDGE_OPTIONS
                        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", name)):
                    report["details"].append(
                        "scenario Compose network name, driver, internal flag, or isolated gateway option is invalid"
                    )
                    return report
                expected_networks.append(name)
            if len(expected_networks) != len(set(expected_networks)):
                report["details"].append("scenario Compose network names are not unique")
                return report
            networks: list[dict[str, Any]] = []
            for name in expected_networks:
                inspected = self._guest_exec(
                    vmid, ["/usr/bin/docker", "network", "inspect", "--format", "{{json .}}", name],
                    scenario_id=scenario_id, host_id=host_id, timeout=30)
                if int(inspected.get("exitcode", 1)) != 0:
                    report["details"].append(f"Docker network inspect failed for {name}")
                    return report
                try:
                    network = json.loads(inspected.get("stdout", ""))
                except (TypeError, ValueError):
                    report["details"].append(f"Docker network inspect returned invalid evidence for {name}")
                    return report
                if not isinstance(network, dict) or network.get("Name") != name:
                    report["details"].append(f"Docker network identity did not match for {name}")
                    return report
                options = network.get("Options")
                isolated_gateway = isinstance(options, dict) and options.get(_ISOLATED_BRIDGE_OPT) == "isolated"
                networks.append({"name": name, "internal": network.get("Internal") is True,
                                 "driver": network.get("Driver"),
                                 "isolated_gateway": isolated_gateway})
            report["evidence"]["docker_networks"] = networks
            report["checked"] = True
            report["isolated"] = all(item["internal"] and item["driver"] == "bridge"
                                     and item["isolated_gateway"] for item in networks)
            if not report["isolated"]:
                report["details"].append(
                    "one or more scenario Docker networks are not bridge/internal/isolated"
                )
            return report
        except (PveError, ProxmoxBackendError, KeyError, TypeError, ValueError) as exc:
            report["details"].append(str(redact(str(exc))))
            return report

    # ================================================================== training mode (student SSH)
    # Everything below runs only for deploy_mode="training". Analysis workers never reach it.

    def _training_settings(self) -> AccessSettings:
        access = self._access or AccessSettings.from_env()
        try:
            access.validate()
        except AccessError as exc:
            raise ProxmoxBackendError(str(exc)) from None
        self._access = access
        # The client guard accepts training-only endpoints only while these settings are attached.
        self.client.access = access
        return access

    def _access_bridge_report(self, access: AccessSettings) -> dict[str, Any]:
        """Same read-only proof as V1, for the access bridge: no uplink port, no host address."""
        try:
            rows = self._get("/api2/json/nodes/pve4-bbf/network")
            matches = [row for row in rows if isinstance(row, Mapping) and row.get("iface") == access.bridge] \
                if isinstance(rows, list) else []
            if len(matches) != 1:
                return {"ok": False, "iface": access.bridge, "errors": [f"{access.bridge} does not exist on the node"]}
            row = matches[0]
            errors = []
            if row.get("type") != "bridge":
                errors.append("access interface is not a Linux bridge")
            if "bridge_ports" not in row or row.get("bridge_ports") != "":   # missing = unknown, not empty
                errors.append("access bridge has a member port (uplink) or it is unverifiable")
            if any(row.get(key) not in (None, "") for key in ("address", "cidr", "gateway", "address6",
                                                                  "cidr6", "gateway6")):
                errors.append("access bridge has a host address or gateway")
            if row.get("bridge_vlan_aware") not in (None, 0, "0", ""):
                errors.append("access bridge must not be VLAN-aware (per-VM firewall is the separation)")
            return {"ok": not errors, "iface": access.bridge, "errors": errors}
        except (PveError, ProxmoxBackendError, TypeError, ValueError) as exc:
            return {"ok": False, "iface": access.bridge, "errors": [str(redact(str(exc)))[:300]]}

    def _datacenter_firewall_enabled(self) -> bool:
        """Per-VM rules are inert unless the datacenter firewall is on. Unreadable means not proven."""
        options = self._get("/api2/json/cluster/firewall/options")
        return isinstance(options, Mapping) and str(options.get("enable", "0")) == "1"

    def training_preflight(self) -> dict[str, Any]:
        """Read-only, fail-closed checks that only the owner's one-time host setup can satisfy."""
        report: dict[str, Any] = {"ok": False, "checks": {}, "errors": []}
        try:
            access = self._training_settings()
        except ProxmoxBackendError as exc:
            report["errors"].append(str(exc))
            return report
        bridge = self._access_bridge_report(access)
        report["checks"]["access_bridge"] = bridge
        report["errors"].extend(bridge["errors"])
        try:
            enabled = self._datacenter_firewall_enabled()
            report["checks"]["datacenter_firewall"] = enabled
            if not enabled:
                report["errors"].append("datacenter firewall is not enabled; per-VM rules would not apply")
        except (PveError, ProxmoxBackendError, TypeError, ValueError):
            report["checks"]["datacenter_firewall"] = None
            report["errors"].append("datacenter firewall state is unreadable (token needs Sys.Audit on /)")
        try:
            self.client.verify_bastion()
            state = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{pve_access.BASTION_VMID}/status/current")
            report["checks"]["bastion"] = state.get("status") if isinstance(state, Mapping) else None
            if report["checks"]["bastion"] != "running":
                report["errors"].append("bastion VM is not running")
        except (PveError, ProxmoxBackendError, TypeError, ValueError) as exc:
            report["checks"]["bastion"] = None
            report["errors"].append(f"bastion VM is not verified: {redact(str(exc))}"[:300])
        report["ok"] = not report["errors"]
        return report

    def _configure_training_network(self, vmid: int, scenario_id: str, host_id: str,
                                    access: AccessSettings, ip: str) -> None:
        """While the clone is still stopped: one NIC + hypervisor firewall, then read both back."""
        if self.settings.mode == "dry-run":
            return
        self._await_operation(self.client.configure_training_nic(
            vmid, scenario_id=scenario_id, host_id=host_id, backend_instance=_BACKEND_INSTANCE,
            net0=pve_access.net0_value(access), ipconfig0=pve_access.ipconfig0_value(access, ip)))
        for method, suffix, data in (
                ("PUT", "firewall/options", dict(pve_access.FIREWALL_OPTIONS)),
                ("POST", "firewall/ipset", {"name": pve_access.IPFILTER_SET}),
                ("POST", f"firewall/ipset/{pve_access.IPFILTER_SET}", {"cidr": ip}),
                ("POST", "firewall/rules", pve_access.firewall_rule(access))):
            self._await_operation(self.client.request_owned_firewall(
                method, vmid, suffix, scenario_id=scenario_id, host_id=host_id,
                backend_instance=_BACKEND_INSTANCE, data=data))
        errors = self._training_static_errors(vmid, self._assert_owned(vmid, scenario_id, host_id), access, ip)
        if errors:
            raise ProxmoxBackendError("training network read-back failed: " + "; ".join(errors))

    def _training_static_errors(self, vmid: int, config: Mapping[str, Any], access: AccessSettings,
                                ip: str) -> list[str]:
        errors = pve_access.training_nic_errors(config, access, ip)
        base = f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/firewall"
        errors += pve_access.firewall_errors(self._get(f"{base}/options"), self._get(f"{base}/rules"),
                                             self._get(f"{base}/ipset/{pve_access.IPFILTER_SET}"), access, ip)
        return errors

    def _guest_access_iface(self, vmid: int, config: Mapping[str, Any], scenario_id: str,
                            host_id: str) -> str:
        """Map net0's PVE MAC to the guest interface name (never guess `ens18`)."""
        mac = pve_access.parse_net(str(config.get("net0", ""))).get("macaddr", "").lower()
        links = self._guest_exec(vmid, ["/usr/sbin/ip", "-j", "link", "show"],
                                 scenario_id=scenario_id, host_id=host_id, timeout=20)
        try:
            rows = json.loads(links.get("stdout", "")) if int(links.get("exitcode", 1)) == 0 else []
        except (TypeError, ValueError):
            rows = []
        names = [row.get("ifname") for row in rows if isinstance(row, Mapping)
                 and str(row.get("address", "")).lower() == mac and mac]
        if len(names) != 1 or not isinstance(names[0], str):
            raise ProxmoxBackendError("guest access interface could not be matched to net0's MAC address")
        return names[0]

    def _apply_guest_nft(self, vmid: int, scenario_id: str, host_id: str, ip: str) -> str:
        config = self._assert_owned(vmid, scenario_id, host_id)
        iface = self._guest_access_iface(vmid, config, scenario_id, host_id)
        try:
            ruleset = pve_access.render_guest_nft(iface, ip)
        except AccessError as exc:
            raise ProxmoxBackendError(str(exc)) from None
        self._guest_write(vmid, pve_access.NFT_GUEST, ruleset, scenario_id, host_id)
        # Applied through the template's mandatory boot unit (ordered before docker.service), so the
        # same ruleset comes back on ANY reboot, managed or not. No unit => fail closed.
        applied = self._guest_exec(vmid, ["/usr/bin/systemctl", "restart", pve_access.NFT_UNIT],
                                   scenario_id=scenario_id, host_id=host_id, timeout=30)
        if int(applied.get("exitcode", 1)) != 0:
            raise ProxmoxBackendError(f"guest access filter unit {pve_access.NFT_UNIT} could not be applied")
        return iface

    def _training_reset_gate(self, reservation_db: sqlite3.Connection, config: Mapping[str, Any],
                             vmid: int) -> str | None:
        """None for analysis workers (zero-NIC rule applies unchanged); the lease IP for training."""
        description = _description(config.get("description", ""))
        if "deploy_mode" not in description:
            return None
        if description.get("deploy_mode") != "training":
            raise ProxmoxBackendError("worker carries an unknown deploy mode")
        access = self._training_settings()
        lease = pve_access.lease_for(reservation_db, vmid)
        if lease is None or lease["state"] != "active" or lease["ip"] != description.get("access_ip"):
            raise ProxmoxBackendError("training worker has no matching active access lease")
        errors = self._training_static_errors(vmid, config, access, lease["ip"])
        if errors:
            raise ProxmoxBackendError("refusing reset: training topology is not exact: " + "; ".join(errors))
        return lease["ip"]

    def _training_isolation_report(self, scenario_id: str, *, vmid: int, host_id: str,
                                   config: Mapping[str, Any],
                                   reservation_db: sqlite3.Connection | None) -> dict[str, Any]:
        if reservation_db is None:
            with _placement_lock(self.settings.reservation_db) as db:
                return self._training_isolation_report(scenario_id, vmid=vmid, host_id=host_id,
                                                       config=config, reservation_db=db)
        report: dict[str, Any] = {"isolated": False, "checked": False,
                                  "evidence": {"backend": "proxmox", "vmid": vmid, "deploy_mode": "training"},
                                  "details": []}
        details = report["details"]
        try:
            description = _description(config.get("description", ""))
            if description.get("deploy_mode") != "training":
                details.append("worker carries an unknown deploy mode")
                return report
            access = self._training_settings()
            # 1. Ownership nonce + durable lease agree with what PVE says about this VM.
            held = _reservation(reservation_db, vmid)
            try:
                held_nonce = json.loads(held.get("recovery_identity_json") or "{}").get("creation_nonce") \
                    if held else None
            except (TypeError, ValueError):
                held_nonce = None
            if (held is None or held["scenario_id"] != scenario_id or held["host_id"] != host_id
                    or not held_nonce or held_nonce != description.get("creation_nonce")):
                details.append("training worker does not match its durable reservation and creation nonce")
                return report
            lease = pve_access.lease_for(reservation_db, vmid)
            ip = description.get("access_ip")
            if (lease is None or lease["state"] != "active" or lease["ip"] != ip
                    or lease["scenario_id"] != scenario_id or lease["host_id"] != host_id):
                details.append("training worker has no matching active access lease")
                return report
            report["evidence"]["access_ip"] = ip
            # 2. Hypervisor view: exactly one access NIC, no gateway, per-VM firewall exact, datacenter on.
            static_errors = self._training_static_errors(vmid, config, access, ip)
            report["evidence"]["vm_nics"] = sorted(key for key, value in config.items()
                                                   if re.fullmatch(r"net\d+", str(key)) and value)
            try:
                datacenter = self._datacenter_firewall_enabled()
            except (PveError, ProxmoxBackendError, TypeError, ValueError):
                datacenter = False
            report["evidence"]["datacenter_firewall"] = datacenter
            if not datacenter:
                static_errors.append("datacenter firewall is not proven enabled")
            if static_errors:
                report["checked"] = True
                details.extend(static_errors)
                return report
            status = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/current")
            report["evidence"]["vm_state"] = status.get("status", "unknown")
            if status.get("status") != "running":
                details.append("guest isolation could not be checked while VM is stopped")
                return report
            # 3. Guest view: no default route, only the leased address, filter loaded.
            iface = self._guest_access_iface(vmid, config, scenario_id, host_id)
            routes = self._guest_exec(vmid, ["/usr/sbin/ip", "-j", "-4", "route", "show", "default"],
                                      scenario_id=scenario_id, host_id=host_id, timeout=20)
            addresses = self._guest_exec(vmid, ["/usr/sbin/ip", "-j", "-4", "addr", "show", "dev", iface],
                                         scenario_id=scenario_id, host_id=host_id, timeout=20)
            nft = self._guest_exec(vmid, ["/usr/sbin/nft", "-j", "list", "table", "inet", pve_access.NFT_TABLE],
                                   scenario_id=scenario_id, host_id=host_id, timeout=20)
            guest_errors: list[str] = []
            try:
                default_routes = json.loads(routes.get("stdout") or "[]")
                assigned = [info.get("local") for row in json.loads(addresses.get("stdout") or "[]")
                            for info in row.get("addr_info", [])]
            except (TypeError, ValueError, AttributeError):
                default_routes, assigned = None, None
            if int(routes.get("exitcode", 1)) != 0 or default_routes != []:
                guest_errors.append("guest has a default route (or it is unreadable)")
            if int(addresses.get("exitcode", 1)) != 0 or assigned != [ip]:
                guest_errors.append("guest access interface does not hold exactly the leased address")
            guest_errors += (pve_access.nft_errors(nft.get("stdout", ""), iface, ip)
                             if int(nft.get("exitcode", 1)) == 0 else ["guest access filter is not loaded"])
            unit = self._guest_exec(vmid, ["/usr/bin/systemctl", "show", pve_access.NFT_UNIT,
                                           "--property=UnitFileState,ActiveState,Before,ExecStart"],
                                    scenario_id=scenario_id, host_id=host_id, timeout=20)
            guest_errors += (pve_access.nft_unit_errors(unit.get("stdout", ""))
                             if int(unit.get("exitcode", 1)) == 0 else [f"{pve_access.NFT_UNIT} is unreadable"])
            jump = self._guest_exec(vmid, ["/usr/bin/docker", "inspect", "--format", "{{json .HostConfig}}",
                                           f"{_project_name(scenario_id)}-{pve_access.JUMP_SERVICE}"],
                                    scenario_id=scenario_id, host_id=host_id, timeout=30)
            try:
                jump_hostconfig = json.loads(jump.get("stdout", "")) if int(jump.get("exitcode", 1)) == 0 else None
            except (TypeError, ValueError):
                jump_hostconfig = None
            guest_errors += pve_access.jump_hostconfig_errors(jump_hostconfig, ip)
            # 4. Compose view: targets unchanged (internal + isolated, no ports); only cr-jump bridges.
            compose_config = self._guest_exec(
                vmid, _compose_command(scenario_id, "config", "--format", "json"),
                scenario_id=scenario_id, host_id=host_id, timeout=60)
            try:
                compose_document = json.loads(compose_config.get("stdout", "")) \
                    if int(compose_config.get("exitcode", 1)) == 0 else {}
            except (TypeError, ValueError):
                compose_document = {}
            guest_errors += pve_access.compose_errors(compose_document, scenario_id, ip)
            networks: list[dict[str, Any]] = []
            access_name = pve_access.access_network_name(scenario_id)
            jump_name = f"{_project_name(scenario_id)}-{pve_access.JUMP_SERVICE}"
            for network_config in (compose_document.get("networks") or {}).values():
                name = network_config.get("name") if isinstance(network_config, dict) else None
                if not isinstance(name, str) or not name.startswith(_project_name(scenario_id) + "-") \
                        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", name):
                    guest_errors.append("scenario Compose network name is invalid")
                    continue
                inspected = self._guest_exec(
                    vmid, ["/usr/bin/docker", "network", "inspect", "--format", "{{json .}}", name],
                    scenario_id=scenario_id, host_id=host_id, timeout=30)
                try:
                    network = json.loads(inspected.get("stdout", "")) if int(inspected.get("exitcode", 1)) == 0 else None
                except (TypeError, ValueError):
                    network = None
                if not isinstance(network, dict) or network.get("Name") != name:
                    guest_errors.append(f"Docker network inspect failed for {name}")
                    continue
                options = network.get("Options") if isinstance(network.get("Options"), dict) else {}
                members = sorted(str(member.get("Name")) for member in (network.get("Containers") or {}).values()
                                 if isinstance(member, dict))
                entry = {"name": name, "internal": network.get("Internal") is True, "driver": network.get("Driver"),
                         "isolated_gateway": options.get(_ISOLATED_BRIDGE_OPT) == "isolated"}
                if name == access_name:
                    entry.update(access=True, containers=members)
                    if (entry["internal"] or entry["driver"] != "bridge"
                            or options.get(pve_access.MASQ_OPT) != "false"
                            or options.get(pve_access.BRIDGE_NAME_OPT) != pve_access.ACCESS_DOCKER_BRIDGE
                            or members != [jump_name]):
                        guest_errors.append("access network must be a non-masquerading bridge holding only cr-jump")
                elif not (entry["internal"] and entry["driver"] == "bridge" and entry["isolated_gateway"]):
                    guest_errors.append(f"lab network {name} is not bridge/internal/isolated")
                networks.append(entry)
            report["evidence"]["docker_networks"] = networks
            report["checked"] = True
            details.extend(guest_errors)
            report["isolated"] = not guest_errors and any(item.get("access") for item in networks)
            if not report["isolated"] and not guest_errors:
                details.append("access network evidence is missing")
            return report
        except (PveError, ProxmoxBackendError, AccessError, KeyError, TypeError, ValueError) as exc:
            details.append(str(redact(str(exc))))
            return report

    # ================================================================== kali-lab mode (Kali VM + Target VM)
    # Runs only for deploy_mode="kali-lab". Analysis workers never reach it.

    def _kali_settings(self) -> KaliLabSettings:
        kali = self._kali or KaliLabSettings.from_env()
        try:
            kali.validate()
        except AccessError as exc:
            raise ProxmoxBackendError(str(exc)) from None
        self._kali = kali
        # The client guard accepts the lab NIC, netplan and Kali-clone writes only while these are attached.
        self.client.kali = kali
        return kali

    def _node_guests(self) -> dict[int, dict[str, Any]]:
        """Running configuration of EVERY VM and container on the node, inside cr-range or not.

        PVE silently leaves out guests the token may not audit, so the token must prove VM.Audit on /vms."""
        permissions = self._get("/api2/json/access/permissions")
        vms = permissions.get("/vms") if isinstance(permissions, Mapping) else None
        if (not isinstance(vms, Mapping) or str(vms.get("VM.Audit")) not in {"1", "True"}
                or any(not isinstance(value, Mapping) or "VM.Audit" not in value
                       for path, value in permissions.items() if str(path).startswith("/vms/"))):
            raise ProxmoxBackendError("the API token cannot audit every VM (needs propagated VM.Audit on /vms); "
                                      "the node guest list is not proven complete")
        guests: dict[int, dict[str, Any]] = {}
        for kind in ("qemu", "lxc"):
            rows = self._get(f"/api2/json/nodes/pve4-bbf/{kind}")
            if not isinstance(rows, list):
                raise ProxmoxBackendError("node guest list could not be read")
            for row in rows:
                vmid = int(row["vmid"])
                config = self._get(f"/api2/json/nodes/pve4-bbf/{kind}/{vmid}/config", params={"current": 1})
                if not isinstance(config, Mapping):
                    raise ProxmoxBackendError(f"configuration of guest {vmid} could not be read")
                guests[vmid] = dict(config)
        pool = self._get("/api2/json/pools/cr-range")
        if (not isinstance(pool, Mapping) or not isinstance(pool.get("members"), list)
                or not _pool_vmids(pool["members"]) <= set(guests)):
            raise ProxmoxBackendError("node guest list does not include every cr-range member")
        return guests

    def _kali_farm_scan(self, kali: KaliLabSettings, exclude: set[int] | frozenset[int] = frozenset()) -> set[str]:
        """Addresses other guests already use. Refuses any guest that connects the lab bridge to a second
        interface: it could forward lab traffic out, whatever the lab VMs' own routes are."""
        used: set[str] = set()
        for vmid, config in sorted(self._node_guests().items()):
            nics = [pve_access.parse_net(str(value)) for key, value in config.items()
                    if re.fullmatch(r"net\d+", str(key)) and value]
            if len(nics) > 1 and any(net.get("bridge") == kali.bridge for net in nics):
                raise ProxmoxBackendError(f"VM {vmid} connects {kali.bridge} to another network; "
                                          "labs are refused until that is removed")
            address = _description(config.get("description", "")).get("access_ip")
            if vmid not in exclude and isinstance(address, str) \
                    and re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", address):
                used.add(address)
        return used

    def kali_preflight(self, ready: Mapping[str, Any]) -> dict[str, Any]:
        """Read-only checks on top of a passed preflight(): bridge, Kali template and room for TWO VMs."""
        report: dict[str, Any] = {"ok": False, "checks": {}, "errors": []}
        errors = report["errors"]
        try:
            kali = self._kali_settings()
            bridge = self._access_bridge_report(kali)
            report["checks"]["access_bridge"] = bridge
            errors.extend(bridge["errors"])
            base = f"/api2/json/nodes/pve4-bbf/qemu/{kali.template_vmid}"
            template, status = self._get(f"{base}/config"), self._get(f"{base}/status/current")
            checks = ready["checks"]
            disks = {key: str(value) for key, value in template.items()
                     if re.fullmatch(r"(?:scsi|sata|virtio|ide|efidisk|tpmstate|unused)\d+", str(key))}
            sizes = [_disk_size_gib(value) or 0 for value in disks.values()]
            agent = str(template.get("agent", ""))
            for passed, message in (
                    (kali.template_vmid in checks["pool_members"], "is not in cr-range"),
                    (template.get("name") == pve_access.KALI_TEMPLATE_NAME, "has the wrong name"),
                    (pve_access.KALI_TEMPLATE_TAGS <= set(str(template.get("tags", "")).split(";")),
                     "lacks its ownership tags"),
                    (str(template.get("template", "0")) == "1" and status.get("status") == "stopped",
                     "is not a stopped template"),
                    (not any(re.fullmatch(r"net\d+", str(key)) and value for key, value in template.items()),
                     "has a NIC"),
                    (agent == "1" or "enabled=1" in agent.split(",") or agent.split(",")[0] == "1",
                     "has no guest agent"),
                    (max(sizes, default=0) > 0 and all(value.startswith("local-lvm:") or value.startswith("none,")
                                                       for value in disks.values()),
                     "has a disk outside local-lvm or of unknown size")):
                if not passed:
                    errors.append(f"Kali template {kali.template_vmid} {message}")
            if (int(checks["node_memory_free_mib"]) < self.settings.reserved_memory_mib + 2 * WORKER_MEMORY_MIB
                    or int(checks["pool_memory_available_mib"]) < 2 * WORKER_MEMORY_MIB):
                errors.append("not enough node or cr-range memory for two lab VMs; notify product owner")
            if max(int(checks["worker_vmid_count"]), int(checks["running_pool_vms"])) + 2 > MAX_WORKER_VMS:
                errors.append("cr-range runtime VM quota has no room for two lab VMs")
            needed = self.settings.datastore_reserve_gib + WORKER_DISK_GIB + sum(sizes)
            if int(checks["datastore_free_bytes"]) < needed * 1024**3:
                errors.append("insufficient local-lvm space for two lab VMs; notify product owner")
            report["template_source"] = {
                "template_vmid": kali.template_vmid, "source_sha256": template_fingerprint(template),
                "source_commit": f"pve-template-{kali.template_vmid}", "host_id": pve_access.KALI_TEMPLATE_NAME}
        except (PveError, ProxmoxBackendError, KeyError, TypeError, ValueError, AttributeError) as exc:
            errors.append(str(redact(str(exc)))[:500])
        report["ok"] = not errors
        return report

    def _up_kali_locked(self, scenario_id: str, compose_yaml: str, *, host_id: str, compose_sha256: str | None,
                        target_ports: list[dict[str, Any]] | None,
                        reservation_db: sqlite3.Connection) -> dict[str, Any]:
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        vm_hosts = {role: _safe_id(value, "host id")
                    for role, value in pve_access.kali_vm_host_ids(host_id).items()}
        kali = self._kali_settings()
        if self.settings.mode != "live":
            raise ProxmoxBackendError("kali-lab mode requires live Proxmox mode")
        held = _reservations(reservation_db)
        labs = pve_access.kali_labs(reservation_db)
        conflict = None
        if any(row["state"] != "active" for row in held):
            conflict = "a durable worker reservation is not active; manual reconciliation is required"
        elif (any(row["scenario_id"] == scenario_id and row["host_id"] in {host_id, *vm_hosts.values()} for row in held)
              or any(lab["scenario_id"] == scenario_id and lab["host_id"] == host_id for lab in labs)):
            conflict = "this scenario host already holds a durable reservation"
        elif len(held) + 2 > MAX_WORKER_VMS:
            conflict = "the approved worker VM limit has no room for two lab VMs"
        if conflict:
            return {"ok": False, "state": "reservation_conflict", "error": conflict}
        if not isinstance(compose_yaml, str) or not compose_yaml:
            raise ProxmoxBackendError("Compose document is empty")
        if compose_sha256 and not secrets.compare_digest(
                hashlib.sha256(compose_yaml.encode()).hexdigest(), compose_sha256):
            raise ProxmoxBackendError("source Compose digest mismatch")
        _, parsed = _normalize_compose(compose_yaml, scenario_id)
        demo_files = _demo_app_files(parsed)
        try:        # validate the whole target document before any write
            ports = pve_access.validate_target_ports(target_ports, parsed["services"])
            pve_access.kali_target_compose(parsed, scenario_id, "10.0.0.2", ports)
        except AccessError as exc:
            raise ProxmoxBackendError(str(exc)) from None
        ready = self.preflight()
        if not ready["ok"]:
            return {"ok": False, "state": "preflight_failed", "preflight": ready}
        kali_ready = self.kali_preflight(ready)
        if not kali_ready["ok"]:
            return {"ok": False, "state": "preflight_failed", "error": "; ".join(kali_ready["errors"]),
                    "kali_preflight": kali_ready}
        taken = ({row["vmid"] for row in held} | {lease["vmid"] for lease in pve_access.leases(reservation_db)}
                 | {vmid for lab in labs for vmid in (lab["kali_vmid"], lab["target_vmid"])})
        try:
            farm_used = self._kali_farm_scan(kali)
            kali_vmid = self._next_vmid(exclude=taken)
            target_vmid = self._next_vmid(exclude=taken | {kali_vmid})
            lab = pve_access.allocate_kali_lab(
                reservation_db, kali, scenario_id=scenario_id, host_id=host_id, lab_nonce=secrets.token_hex(16),
                kali_vmid=kali_vmid, target_vmid=target_vmid, ports=ports, farm_used=farm_used)
        except (PveError, ProxmoxBackendError, AccessError) as exc:
            return {"ok": False, "state": "failed", "error": str(redact(str(exc)))}
        result: dict[str, Any] = {
            "ok": False, "state": "creating", "deploy_mode": pve_access.KALI_LAB_MODE, "scenario_id": scenario_id,
            "vmid": kali_vmid, "target_vmid": target_vmid, "subnet": lab["subnet"],
            "kali_ip": lab["kali_ip"], "target_ip": lab["target_ip"]}
        try:
            compose, document = pve_access.kali_target_compose(parsed, scenario_id, lab["target_ip"], ports)
            digest = hashlib.sha256(compose.encode()).hexdigest()
            vms = {pve_access.ROLE_ATTACKER: (kali_vmid, lab["kali_ip"], kali_ready["template_source"]),
                   pve_access.ROLE_TARGET: (target_vmid, lab["target_ip"], ready["checks"]["template_source"])}
            for role, (vmid, ip, source) in vms.items():
                self._create_lab_vm(reservation_db, kali, lab, role=role, vmid=vmid, ip=ip, source=source,
                                    host_id=vm_hosts[role], digest=digest)
            # Another API instance keeps its own database: re-read the farm now that our VMs name their /30.
            network = ipaddress.IPv4Network(lab["subnet"])
            if any(ipaddress.IPv4Address(ip) in network
                   for ip in self._kali_farm_scan(kali, exclude={kali_vmid, target_vmid})):
                raise ProxmoxBackendError("another API instance took the same lab subnet")
            for role, (vmid, _, _) in vms.items():
                self._lab_vm_owned(reservation_db, lab, vmid, vm_hosts[role])
                self._owned_write("POST", f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/start", {},
                                  scenario_id, vm_hosts[role], "start owned lab VM")
            for role, (vmid, ip, _) in vms.items():
                self._wait_qga(vmid, scenario_id, vm_hosts[role])
                self._configure_lab_address(vmid, scenario_id, vm_hosts[role], ip, lab["lab_nonce"])
            self._start_target_compose(target_vmid, scenario_id, vm_hosts[pve_access.ROLE_TARGET],
                                       compose, demo_files, set(document["services"]))
            result["isolation"] = {}
            for role, (vmid, _, _) in vms.items():
                isolation = self.isolation_report(scenario_id, vmid=vmid, host_id=vm_hosts[role],
                                                  reservation_db=reservation_db)
                result["isolation"][role] = isolation
                if not isolation.get("checked") or not isolation.get("isolated"):
                    raise ProxmoxBackendError(f"{role} VM isolation verification failed; deployment rejected: "
                                              + "; ".join(isolation.get("details", [])))
            for role, (vmid, _, _) in vms.items():
                _persist_reservation(reservation_db, scenario_id=scenario_id, host_id=vm_hosts[role],
                                     vmid=vmid, state="active")
            pve_access.set_kali_lab_state(reservation_db, scenario_id, host_id, "active")
            result.update(ok=True, state="running", compose_sha256=digest,
                          generation_id=_reservation(reservation_db, kali_vmid)["generation_id"])
            return result
        except (PveError, ProxmoxBackendError, AccessError, sqlite3.Error, KeyError, TypeError, ValueError) as exc:
            # The lab was never handed out: remove whatever exists, keep the /30 unless both VMs are proven gone.
            result.update(ok=False, state="failed", error=str(redact(str(exc))))
            try:
                result["cleanup"] = self._down_kali_locked(scenario_id, host_id, reservation_db)
            except (PveError, ProxmoxBackendError, AccessError, sqlite3.Error) as cleanup_exc:
                result["cleanup"] = {"ok": False, "error": str(redact(str(cleanup_exc)))}
            return result

    def _create_lab_vm(self, reservation_db: sqlite3.Connection, kali: KaliLabSettings, lab: Mapping[str, Any], *,
                       role: str, vmid: int, ip: str, source: Mapping[str, Any], host_id: str, digest: str) -> None:
        """Reserve, clone, take ownership of and wire one stopped lab VM."""
        scenario_id = lab["scenario_id"]
        attacker = role == pve_access.ROLE_ATTACKER
        template = kali.template_vmid if attacker else 900000
        nonce = secrets.token_hex(6)
        pending_name = f"cr-pending-{_pve_vm_name_id(scenario_id[:16])}-{nonce}"
        identity = {"scenario_id": scenario_id, "host_id": host_id, "vmid": vmid}
        _persist_reservation(reservation_db, **identity, state="clone_requested", provisional_name=pending_name,
                             source_metadata=source, delete_intent="not_requested",
                             recovery_identity=_recovery_identity(scenario_id, host_id, nonce, template))
        journal = len(self.client.records)
        try:
            self._clone_worker(vmid, pending_name, template_vmid=template, on_task=lambda upid: _persist_reservation(
                reservation_db, **identity, state="cloning", clone_upid=upid))
        except PveError:
            sent = [entry for entry in self.client.records[journal:] if entry.get("method") == "POST"
                    and str(entry.get("path", "")).endswith("/clone")]
            if not sent or sent[-1].get("http_status") in {400, 401, 403}:
                _clear_reservation(reservation_db, **identity)      # no clone task was ever created
            raise
        _persist_reservation(reservation_db, **identity, state="clone_complete")
        description = json.dumps(
            {"created_by": OWNER, "scenario_id": scenario_id, "host_id": host_id, "role": "worker",
             "created_at": datetime.now(timezone.utc).isoformat(), "template": template, "compose_sha256": digest,
             "backend_instance": _BACKEND_INSTANCE, "creation_nonce": nonce,
             "reservation_owner": _reservation_owner(reservation_db), "deploy_mode": pve_access.KALI_LAB_MODE,
             "lab_role": role, "lab_host_id": lab["host_id"], "lab_nonce": lab["lab_nonce"], "access_ip": ip},
            sort_keys=True, separators=(",", ":"))
        scenario_name = _pve_vm_name_id(scenario_id[:20])
        self.client.configure_creating_clone(
            vmid, pending_name=pending_name, source_metadata=source, creation_nonce=nonce,
            data={"name": f"cr-{scenario_name}-{'kali' if attacker else 'worker'}",
                  "cores": WORKER_VCPUS, "memory": WORKER_MEMORY_MIB, "description": description,
                  "tags": f"cyberrange;cr-scn-{scenario_name};cr-role-worker;cr-inst-{_BACKEND_INSTANCE}"})
        self._lab_vm_owned(reservation_db, lab, vmid, host_id)
        self._await_operation(self.client.configure_lab_nic(vmid, scenario_id=scenario_id, host_id=host_id,
                                                            backend_instance=_BACKEND_INSTANCE,
                                                            lab_nonce=lab["lab_nonce"]))
        errors = pve_access.kali_nic_errors(self._lab_vm_owned(reservation_db, lab, vmid, host_id), kali)
        if errors:
            raise ProxmoxBackendError("lab network read-back failed: " + "; ".join(errors))

    def _lab_vm_owned(self, reservation_db: sqlite3.Connection, lab: Mapping[str, Any], vmid: int,
                      host_id: str) -> dict[str, Any]:
        """Live ownership + durable reservation nonce + lab nonce for one VM of this exact lab."""
        role = next((r for r, key in ((pve_access.ROLE_ATTACKER, "kali_vmid"), (pve_access.ROLE_TARGET, "target_vmid"))
                     if lab[key] == vmid), None)
        if role is None or pve_access.kali_vm_host_ids(lab["host_id"])[role] != host_id:
            raise ProxmoxBackendError("VM does not belong to this lab")
        config = self._assert_owned(vmid, lab["scenario_id"], host_id)
        description = _description(config.get("description", ""))
        held = _reservation(reservation_db, vmid)
        if held is None or held["scenario_id"] != lab["scenario_id"] or held["host_id"] != host_id:
            raise ProxmoxBackendError("lab VM has no matching durable reservation")
        identity, _ = _reservation_recovery_identity(held, lab["scenario_id"], host_id)
        expected = {"creation_nonce": identity["creation_nonce"], "template": identity["template_vmid"],
                    "deploy_mode": pve_access.KALI_LAB_MODE, "lab_role": role, "lab_host_id": lab["host_id"],
                    "lab_nonce": lab["lab_nonce"],
                    "access_ip": lab["kali_ip" if role == pve_access.ROLE_ATTACKER else "target_ip"]}
        if any(description.get(key) != value for key, value in expected.items()):
            raise ProxmoxBackendError("lab VM does not match its durable reservation and nonces")
        return config

    def _lab_guest_addresses(self, vmid: int, scenario_id: str, host_id: str) -> dict[str, Any]:
        return self._guest_exec(vmid, ["/usr/sbin/ip", "-j", "addr", "show"],
                                scenario_id=scenario_id, host_id=host_id, timeout=20)

    def _lab_guest_errors(self, vmid: int, config: Mapping[str, Any], scenario_id: str, host_id: str,
                          ip: str) -> list[str]:
        route4, route6 = (self._guest_exec(vmid, ["/usr/sbin/ip", "-j", family, "route", "show", "default"],
                                           scenario_id=scenario_id, host_id=host_id, timeout=20)
                          for family in ("-4", "-6"))
        mac = pve_access.parse_net(str(config.get("net0", ""))).get("macaddr", "")
        return pve_access.guest_network_errors(self._lab_guest_addresses(vmid, scenario_id, host_id),
                                               route4, route6, mac, ip)

    def _configure_lab_address(self, vmid: int, scenario_id: str, host_id: str, ip: str,
                               lab_nonce: str) -> None:
        """Static /30 through netplan, IPv6 off. The interface name is detected by net0's MAC, never assumed."""
        config = self._assert_owned(vmid, scenario_id, host_id)
        iface = self._guest_access_iface(vmid, config, scenario_id, host_id)
        self.client.write_lab_netplan(vmid, scenario_id=scenario_id, host_id=host_id,
                                      backend_instance=_BACKEND_INSTANCE, lab_nonce=lab_nonce, iface=iface)
        for command in (["/usr/bin/chmod", "0600", pve_access.NETPLAN_GUEST], ["/usr/sbin/netplan", "apply"],
                        pve_access.disable_ipv6_command(iface)):
            if int(self._guest_exec(vmid, command, scenario_id=scenario_id, host_id=host_id,
                                    timeout=60).get("exitcode", 1)) != 0:
                raise ProxmoxBackendError("guest lab address could not be applied")
        errors: list[str] = []
        for _ in range(_LAB_NETWORK_CHECKS):        # the address appears shortly after `netplan apply` returns
            errors = self._lab_guest_errors(vmid, config, scenario_id, host_id, ip)
            if not errors:
                return
            time.sleep(self.settings.task_poll_interval)
        raise ProxmoxBackendError("guest lab network is not as required: " + "; ".join(errors))

    def _start_target_compose(self, vmid: int, scenario_id: str, host_id: str, compose: str,
                              demo_files: Mapping[str, str], services: set[str]) -> None:
        secret = secrets.token_urlsafe(24)
        files = {"/opt/cr-runtime/docker-compose.yml": compose,
                 _COMPOSE_ENV_GUEST: ("CR_BIND_IP=127.0.0.1\nCR_PG_AUTH_METHOD=trust\n"
                                      f"CR_PG_PASSWORD={secret}\nCR_DB_PASSWORD={secret}\n"), **demo_files}
        for path, content in files.items():
            self._guest_write(vmid, path, content, scenario_id, host_id)
        chmod = self._guest_exec(vmid, ["/usr/bin/chmod", "0600", _COMPOSE_ENV_GUEST],
                                 scenario_id=scenario_id, host_id=host_id, timeout=20)
        if int(chmod.get("exitcode", 1)) != 0:
            raise ProxmoxBackendError("could not restrict permissions on the target Compose environment file")
        started = self._guest_exec(vmid, _compose_command(scenario_id, "up", "--detach", "--pull", "never",
                                                          "--wait", "--wait-timeout", "240"),
                                   scenario_id=scenario_id, host_id=host_id, timeout=900)
        if int(started.get("exitcode", 1)) != 0:
            raise ProxmoxBackendError("target docker compose up failed: " + _safe_guest_diagnostic(
                started.get("stderr") or started.get("stdout"), (secret,)))
        self._require_healthy_compose(self._compose_ps(vmid, scenario_id, host_id), services)

    def _kali_isolation_report(self, scenario_id: str, *, vmid: int, host_id: str, config: Mapping[str, Any],
                               reservation_db: sqlite3.Connection | None) -> dict[str, Any]:
        """Fail-closed evidence for one VM of a kali-lab; the peer VM's PVE config is checked as well."""
        if reservation_db is None:
            with _placement_lock(self.settings.reservation_db) as db:
                return self._kali_isolation_report(scenario_id, vmid=vmid, host_id=host_id,
                                                   config=config, reservation_db=db)
        report: dict[str, Any] = {"isolated": False, "checked": False, "details": [],
                                  "evidence": {"backend": "proxmox", "vmid": vmid,
                                               "deploy_mode": pve_access.KALI_LAB_MODE}}
        details = report["details"]
        try:
            kali = self._kali_settings()
            lab = next((item for item in pve_access.kali_labs(reservation_db) if item["scenario_id"] == scenario_id
                        and vmid in (item["kali_vmid"], item["target_vmid"])), None)
            if lab is None or lab["state"] == "deleting":
                details.append("VM has no matching live lab record")
                return report
            vm_hosts = pve_access.kali_vm_host_ids(lab["host_id"])
            configs = {item: self._lab_vm_owned(reservation_db, lab, item, expected)
                       for item, expected in ((lab["kali_vmid"], vm_hosts[pve_access.ROLE_ATTACKER]),
                                              (lab["target_vmid"], vm_hosts[pve_access.ROLE_TARGET]))}
            attacker = vmid == lab["kali_vmid"]
            if host_id != vm_hosts[pve_access.ROLE_ATTACKER if attacker else pve_access.ROLE_TARGET]:
                details.append("VM host identity does not match its lab role")
                return report
            ip = lab["kali_ip" if attacker else "target_ip"]
            report["evidence"].update(access_ip=ip, vm_nics=sorted(
                key for key, value in configs[vmid].items() if re.fullmatch(r"net\d+", str(key)) and value))
            bridge = self._access_bridge_report(kali)
            errors = list(bridge["errors"])
            for item, item_config in configs.items():
                errors += [f"VM {item}: {error}" for error in pve_access.kali_nic_errors(item_config, kali)]
            # Every call, so also before every terminal command: no guest on the node may be an exit node.
            try:
                self._kali_farm_scan(kali)
            except ProxmoxBackendError as exc:
                errors.append(str(exc))
            if errors or not bridge["ok"]:
                report["checked"] = True
                details.extend(errors or ["access bridge is not verified"])
                return report
            status = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/current")
            if status.get("status") != "running":
                details.append("guest isolation could not be checked while VM is stopped")
                return report
            errors = self._lab_guest_errors(vmid, configs[vmid], scenario_id, host_id, ip)
            if not attacker:
                errors += self._target_docker_errors(vmid, scenario_id, host_id, lab)
            report["checked"] = True
            report["isolated"] = not errors
            details.extend(errors)
            return report
        except (PveError, ProxmoxBackendError, AccessError, KeyError, TypeError, ValueError) as exc:
            details.append(str(redact(str(exc))))
            return report

    def _target_docker_errors(self, vmid: int, scenario_id: str, host_id: str,
                              lab: Mapping[str, Any]) -> list[str]:
        shown = self._guest_exec(vmid, _compose_command(scenario_id, "config", "--format", "json"),
                                 scenario_id=scenario_id, host_id=host_id, timeout=60)
        if int(shown.get("exitcode", 1)) != 0:
            return ["guest Compose configuration could not be read"]
        document = json.loads(shown.get("stdout", ""))
        errors = pve_access.kali_compose_errors(document, lab["target_ip"], lab["ports"])
        if errors:
            return errors
        for key, network in document["networks"].items():
            name = network.get("name") if isinstance(network, Mapping) else None
            if (not isinstance(name, str) or not name.startswith(_project_name(scenario_id) + "-")
                    or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", name)):
                errors.append("scenario Compose network name is invalid")
                continue
            inspected = self._guest_exec(vmid, ["/usr/bin/docker", "network", "inspect", "--format", "{{json .}}", name],
                                         scenario_id=scenario_id, host_id=host_id, timeout=30)
            actual = json.loads(inspected.get("stdout", "")) if int(inspected.get("exitcode", 1)) == 0 else {}
            options = actual.get("Options") if isinstance(actual.get("Options"), Mapping) else {}
            if str(key).startswith(pve_access.PUBLISH_PREFIX):
                correct = actual.get("Internal") is False and options.get(pve_access.MASQ_OPT) == "false"
            else:
                correct = actual.get("Internal") is True and options.get(_ISOLATED_BRIDGE_OPT) == "isolated"
            if actual.get("Name") != name or actual.get("Driver") != "bridge" or not correct:
                errors.append(f"Docker network {name} is not isolated as required")
        return errors

    def _reap_lab_orphan(self, reservation_db: sqlite3.Connection, scenario_id: str,
                         vm_host: str) -> dict[str, Any] | None:
        """Destroy an unreserved cr-range VM of this lab that carries this database's owner token.

        None means only that there was nothing to destroy; `_lab_vms_left` decides whether the VM is gone."""
        try:
            scan = self._scan_owned_workers(reservation_db, scenario_id=scenario_id)
            left = [worker for worker in scan["owned"] + scan["reserved"] if worker["host_id"] == vm_host]
            for worker in left:
                if worker["reserved"] or not worker["ours"]:
                    return {"ok": False, "state": "uncertain", "vmid": worker["vmid"],
                            "error": f"VM {worker['vmid']} of this lab still exists and was not touched"}
            outcome = self._reap_locked(left)
        except (PveError, ProxmoxBackendError, KeyError, TypeError, ValueError, AttributeError) as exc:
            return {"ok": False, "state": "uncertain",
                    "error": f"lab VM removal is not proven: {redact(str(exc))}"}
        if outcome["errors"]:
            return {"ok": False, "state": "uncertain", **outcome["errors"][0]}
        if outcome["reaped"]:
            return {"ok": True, "state": "removed", "vmid": outcome["reaped"][0], "recovered_orphan": True}
        return None

    def _lab_vms_left(self, reservation_db: sqlite3.Connection, scenario_id: str,
                      vmids: Mapping[str, set[int]]) -> dict[str, dict[str, Any]]:
        """Final proof of removal, from EVERY guest on the node: in the pool or not, tagged or not.

        `vmids` maps each lab VM's host id to the VMIDs it is known to have used. When no record names one,
        any unreserved worker-range guest that does not identify itself as another worker could be this VM,
        so it blocks the proof. Returns the VMs that are not proven gone; raises if the proof is incomplete."""
        with self.client.node_census():
            guests = self._node_guests()
        reservations = {row["vmid"]: (row["scenario_id"], row["host_id"]) for row in _reservations(reservation_db)}
        identities: dict[int, tuple[str, str] | None] = {}
        for vmid, config in guests.items():
            description = _description(config.get("description", ""))
            identity = (description.get("scenario_id"), description.get("host_id"))
            valid = description.get("created_by") == OWNER and all(
                isinstance(value, str) and _ID_RE.fullmatch(value) for value in identity)
            identities[vmid] = identity if valid else None
        left: dict[str, dict[str, Any]] = {}
        for vm_host, known in vmids.items():
            present = {vmid for vmid, identity in identities.items() if identity == (scenario_id, vm_host)}
            # A known VMID may be in use again, but only by the worker that now holds its reservation.
            present |= {vmid for vmid in known if vmid in guests
                        and (identities[vmid] is None or identities[vmid] != reservations.get(vmid))}
            if not known:
                present |= {vmid for vmid, identity in identities.items() if identity is None
                            and 900100 <= vmid <= 900999 and vmid not in PROTECTED_VMIDS
                            and vmid not in reservations}
            if present:
                left[vm_host] = {"ok": False, "state": "uncertain", "vmid": min(present),
                                 "error": "removal is not proven; still on the node: "
                                          + ", ".join(f"VM {vmid}" for vmid in sorted(present))}
                continue
            for vmid in sorted(known - set(reservations)):
                self._verify_worker_absent(vmid)        # PVE also confirms that the VMID is free cluster-wide
        return left

    def down_kali_lab(self, scenario_id: str, *, host_id: str) -> dict[str, Any]:
        """Verified, idempotent teardown of BOTH lab VMs; frees the /30 only when both are proven gone.

        Works from durable records alone, so it still runs after kali-lab mode was switched off."""
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            return self._down_kali_locked(scenario_id, host_id, reservation_db)

    def _down_kali_locked(self, scenario_id: str, host_id: str,
                          reservation_db: sqlite3.Connection) -> dict[str, Any]:
        lab = pve_access.kali_lab(reservation_db, scenario_id, host_id)
        vms: dict[str, Any] = {}
        vm_hosts = pve_access.kali_vm_host_ids(host_id)
        vmids: dict[str, set[int]] = {vm_host: set() for vm_host in vm_hosts.values()}
        if lab is not None:
            vmids[vm_hosts[pve_access.ROLE_ATTACKER]].add(lab["kali_vmid"])
            vmids[vm_hosts[pve_access.ROLE_TARGET]].add(lab["target_vmid"])
            pve_access.set_kali_lab_state(reservation_db, scenario_id, host_id, "deleting")
        for role, vm_host in vm_hosts.items():
            held = next((row for row in _reservations(reservation_db)
                         if row["scenario_id"] == scenario_id and row["host_id"] == vm_host), None)
            if held is None:
                vms[role] = {"ok": True, "state": "no_reservation"}
                continue
            vmids[vm_host].add(held["vmid"])
            error = None
            if held["state"] == "active":
                try:
                    vms[role] = self._down_locked(scenario_id, vmid=held["vmid"], host_id=vm_host,
                                                  reservation_db=reservation_db)
                    continue
                except (PveError, ProxmoxBackendError, sqlite3.Error) as exc:
                    error = str(redact(str(exc)))
            # Partial lifecycles (interrupted clone or delete) are removed only with exact task proof.
            try:
                vms[role] = self._recover_down_locked(scenario_id, vm_host, reservation_db)
            except (PveError, ProxmoxBackendError, sqlite3.Error) as exc:
                vms[role] = {"ok": False, "state": "uncertain", "vmid": held["vmid"], "error": str(redact(str(exc)))}
            if error and not vms[role].get("ok"):
                vms[role]["down_error"] = error
        # A missing reservation row proves nothing: check the farm itself before calling the lab removed.
        for role, vm_host in vm_hosts.items():
            if vms[role].get("ok") is True:
                reaped = self._reap_lab_orphan(reservation_db, scenario_id, vm_host)
                if reaped is not None:
                    vms[role] = reaped
                    vmids[vm_host] |= {reaped["vmid"]} if reaped["ok"] else set()
        unproven = {vm_host: vmids[vm_host] for role, vm_host in vm_hosts.items() if vms[role].get("ok") is True}
        if unproven:
            try:
                left = self._lab_vms_left(reservation_db, scenario_id, unproven)
            except (PveError, ProxmoxBackendError, KeyError, TypeError, ValueError, AttributeError) as exc:
                error = {"ok": False, "state": "uncertain",
                         "error": f"lab VM removal is not proven: {redact(str(exc))}"}
                left = {vm_host: dict(error) for vm_host in unproven}
            for role, vm_host in vm_hosts.items():
                vms[role] = left.get(vm_host, vms[role])
        ok = all(item.get("ok") is True for item in vms.values())
        if ok:
            pve_access.free_kali_lab(reservation_db, scenario_id, host_id)
        result = {"backend": "proxmox", "scenario_id": scenario_id, "ok": ok, "vms": vms,
                  "state": "removed" if ok else "uncertain", "subnet_released": ok and lab is not None}
        if not ok:
            result["error"] = "; ".join(f"{role}: {item.get('down_error') or item.get('error') or 'not confirmed'}"
                                        for role, item in vms.items() if not item.get("ok"))
        return result

    # ================================================================== windows-target mode (single Windows VM)
    # Runs only via up_windows_target/down_windows_target/windows_health. Analysis/training/kali workers never
    # reach it. A single Windows guest is a linked clone of the protected template 80000 (80000 is never
    # modified or deleted), with one e1000 NIC on vmbr991 and the guest agent enabled before boot. AD and
    # Horizon stay out of scope (B4 design 2/7).

    def _windows_settings(self) -> WindowsTargetSettings:
        windows = self._windows or WindowsTargetSettings.from_env()
        try:
            windows.validate()
        except AccessError as exc:
            raise ProxmoxBackendError(str(exc)) from None
        self._windows = windows
        # The client guard accepts the 80000 clone, the NIC+agent write and windows ownership only while this
        # settings object is attached.
        self.client.windows = windows
        return windows

    def _windows_farm_scan(self, windows: WindowsTargetSettings) -> None:
        """Refuse any guest on the node that connects the isolated bridge to a second interface (a possible
        exit node), whatever the Windows VM's own config is."""
        for vmid, config in sorted(self._node_guests().items()):
            nics = [pve_access.parse_net(str(value)) for key, value in config.items()
                    if re.fullmatch(r"net\d+", str(key)) and value]
            if len(nics) > 1 and any(net.get("bridge") == windows.bridge for net in nics):
                raise ProxmoxBackendError(f"VM {vmid} connects {windows.bridge} to another network; "
                                          "windows targets are refused until that is removed")

    def windows_preflight(self, ready: Mapping[str, Any]) -> dict[str, Any]:
        """Read-only checks on top of a passed preflight(): the isolated bridge, the protected Windows template
        80000 (read only, to fingerprint it as the clone source), and pool room/memory for one 4096 MiB VM."""
        report: dict[str, Any] = {"ok": False, "checks": {}, "errors": []}
        errors: list[str] = []
        try:
            windows = self._windows_settings()
            bridge = self._access_bridge_report(windows)
            report["checks"]["access_bridge"] = bridge
            errors.extend(bridge["errors"])
            template = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{windows.template_vmid}/config",
                                 params={"current": 1})
            if not isinstance(template, Mapping):
                errors.append(f"Windows template {windows.template_vmid} config could not be read")
            else:
                if str(template.get("template", "")) not in {"1", "True"}:
                    errors.append(f"VMID {windows.template_vmid} is not a template")
                report["checks"]["template_name"] = template.get("name")
            checks = ready.get("checks", {})
            if int(checks.get("pool_memory_available_mib", 0)) < pve_access.WIN_MEMORY_MIB:
                errors.append("cr-range memory budget has no room for a 4096 MiB Windows VM")
            report["errors"] = errors
            report["ok"] = not errors
            if report["ok"]:
                report["template_source"] = {
                    "template_vmid": windows.template_vmid,
                    "source_sha256": template_fingerprint(template),
                    "source_commit": f"pve-template-{windows.template_vmid}",
                    "host_id": pve_access.WIN_TEMPLATE_NAME}
        except (PveError, ProxmoxBackendError, AccessError) as exc:
            report["errors"] = errors + [str(redact(str(exc)))]
        return report

    def up_windows_target(self, scenario_id: str, *, host_id: str = "windows",
                          guest: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Clone, isolate, boot and verify ONE Windows Server VM. Mock-only in this worker; the Lead runs the
        live PVE verification.

        ``guest`` is the planned guest spec. This backend deploys exactly one guest (pve_access.WIN_GUEST_SPEC);
        a plan that names another template, OS, release or size is refused, never silently replaced."""
        if guest is not None:
            mismatch = pve_access.windows_guest_spec_errors(guest)
            if mismatch:
                raise ProxmoxBackendError("planned Windows guest is not the guest this backend deploys: "
                                          + "; ".join(mismatch))
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            return self._up_windows_locked(scenario_id, host_id=host_id, reservation_db=reservation_db)

    def _up_windows_locked(self, scenario_id: str, *, host_id: str,
                           reservation_db: sqlite3.Connection) -> dict[str, Any]:
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        windows = self._windows_settings()
        if self.settings.mode != "live":
            raise ProxmoxBackendError("windows-target mode requires live Proxmox mode")
        held = _reservations(reservation_db)
        conflict = None
        if any(row["state"] != "active" for row in held):
            conflict = "a durable worker reservation is not active; manual reconciliation is required"
        elif any(row["scenario_id"] == scenario_id and row["host_id"] == host_id for row in held):
            conflict = "this scenario host already holds a durable reservation"
        elif len(held) + 1 > MAX_WORKER_VMS:
            conflict = "the approved worker VM limit has no room for another VM"
        if conflict:
            return {"ok": False, "state": "reservation_conflict", "error": conflict}
        ready = self.preflight()
        if not ready["ok"]:
            return {"ok": False, "state": "preflight_failed", "preflight": ready}
        win_ready = self.windows_preflight(ready)
        if not win_ready["ok"]:
            return {"ok": False, "state": "preflight_failed", "error": "; ".join(win_ready["errors"]),
                    "windows_preflight": win_ready}
        taken = {row["vmid"] for row in held} | {lease["vmid"] for lease in pve_access.leases(reservation_db)}
        try:
            self._windows_farm_scan(windows)
            vmid = self._next_vmid(exclude=taken)
        except (PveError, ProxmoxBackendError, AccessError) as exc:
            return {"ok": False, "state": "failed", "error": str(redact(str(exc)))}
        result: dict[str, Any] = {"ok": False, "state": "creating", "deploy_mode": pve_access.WIN_TARGET_MODE,
                                  "scenario_id": scenario_id, "vmid": vmid, "host_id": host_id}
        try:
            self._create_windows_vm(reservation_db, windows, scenario_id=scenario_id, host_id=host_id,
                                    vmid=vmid, source=win_ready["template_source"])
            self._owned_write("POST", f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/start", {},
                              scenario_id, host_id, "start owned windows VM")
            self._wait_windows_qga(vmid, scenario_id, host_id)
            isolation = self.isolation_report(scenario_id, vmid=vmid, host_id=host_id,
                                              reservation_db=reservation_db)
            result["isolation"] = isolation
            if not isolation.get("checked") or not isolation.get("isolated"):
                raise ProxmoxBackendError("windows VM isolation verification failed; deployment rejected: "
                                          + "; ".join(isolation.get("details", [])))
            _persist_reservation(reservation_db, scenario_id=scenario_id, host_id=host_id,
                                 vmid=vmid, state="active")
            result.update(ok=True, state="running",
                          generation_id=_reservation(reservation_db, vmid)["generation_id"])
            return result
        except (PveError, ProxmoxBackendError, AccessError, sqlite3.Error, KeyError, TypeError, ValueError) as exc:
            result.update(ok=False, state="failed", error=str(redact(str(exc))))
            try:
                result["cleanup"] = self._down_windows_locked(scenario_id, host_id, reservation_db)
            except (PveError, ProxmoxBackendError, AccessError, sqlite3.Error) as cleanup_exc:
                result["cleanup"] = {"ok": False, "error": str(redact(str(cleanup_exc)))}
            return result

    def _create_windows_vm(self, reservation_db: sqlite3.Connection, windows: WindowsTargetSettings, *,
                           scenario_id: str, host_id: str, vmid: int, source: Mapping[str, Any]) -> None:
        """Reserve, linked-clone 80000, take ownership of, and wire one stopped Windows VM (NIC+agent before start)."""
        nonce = secrets.token_hex(6)
        pending_name = f"cr-pending-{_pve_vm_name_id(scenario_id[:16])}-{nonce}"
        identity = {"scenario_id": scenario_id, "host_id": host_id, "vmid": vmid}
        _persist_reservation(reservation_db, **identity, state="clone_requested", provisional_name=pending_name,
                             source_metadata=source, delete_intent="not_requested",
                             recovery_identity=_recovery_identity(scenario_id, host_id, nonce,
                                                                  windows.template_vmid))
        journal = len(self.client.records)
        try:
            self._clone_worker(vmid, pending_name, template_vmid=windows.template_vmid,
                               on_task=lambda upid: _persist_reservation(
                                   reservation_db, **identity, state="cloning", clone_upid=upid))
        except PveError:
            sent = [entry for entry in self.client.records[journal:] if entry.get("method") == "POST"
                    and str(entry.get("path", "")).endswith("/clone")]
            if not sent or sent[-1].get("http_status") in {400, 401, 403}:
                _clear_reservation(reservation_db, **identity)      # no clone task was ever created
            raise
        _persist_reservation(reservation_db, **identity, state="clone_complete")
        scenario_name = _pve_vm_name_id(scenario_id[:20])
        description = json.dumps(
            {"created_by": OWNER, "scenario_id": scenario_id, "host_id": host_id, "role": "worker",
             "created_at": datetime.now(timezone.utc).isoformat(), "template": windows.template_vmid,
             "backend_instance": _BACKEND_INSTANCE, "creation_nonce": nonce,
             "reservation_owner": _reservation_owner(reservation_db), "deploy_mode": pve_access.WIN_TARGET_MODE,
             "lab_role": pve_access.WIN_ROLE},
            sort_keys=True, separators=(",", ":"))
        self.client.configure_creating_clone(
            vmid, pending_name=pending_name, source_metadata=source, creation_nonce=nonce,
            data={"name": f"cr-{scenario_name}-{pve_access.WIN_ROLE}",
                  "cores": windows.cpu, "memory": windows.memory_mib, "description": description,
                  "tags": f"cyberrange;cr-scn-{scenario_name};cr-role-worker;cr-inst-{_BACKEND_INSTANCE}"})
        # A linked clone inherits the template's net0 on vmbr0. On this owned, still-stopped clone that NIC is
        # replaced by the single isolated NIC (and the guest agent enabled) BEFORE any start. The caller starts
        # the VM only if this returns: the pending AND the applied config must both read back as exactly one
        # e1000 net0 on vmbr991 with firewall=1 and a valid MAC. Template 80000 itself is never written.
        self._assert_owned(vmid, scenario_id, host_id)
        self._await_operation(self.client.configure_windows_nic(
            vmid, scenario_id=scenario_id, host_id=host_id, backend_instance=_BACKEND_INSTANCE,
            creation_nonce=nonce))
        config = self._assert_owned(vmid, scenario_id, host_id)
        errors = self._windows_nic_evidence_errors(vmid, config, windows)
        if errors:
            raise ProxmoxBackendError("windows network read-back failed; the VM was not started: "
                                      + "; ".join(errors))

    def _windows_nic_evidence_errors(self, vmid: int, pending: Mapping[str, Any],
                                     windows: WindowsTargetSettings) -> list[str]:
        """NIC proof from the VM's own APPLIED configuration, not only its pending one.

        ``pending`` is the plain /config read (it shows edits that are not applied yet). The applied view is
        /config?current=1: what the VM runs with. Both must pass the NIC guard and must agree; an unreadable
        applied view is a failure, never a pass."""
        applied = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/config", params={"current": 1})
        if not isinstance(applied, Mapping) or not applied:
            return ["the VM's applied (current) configuration could not be read"]
        errors = [f"pending config: {error}" for error in pve_access.windows_nic_errors(pending, windows)]
        errors += [f"applied config: {error}" for error in pve_access.windows_nic_errors(applied, windows)]

        def network_fields(config: Mapping[str, Any]) -> dict[str, str]:
            return {str(key): str(value) for key, value in config.items()
                    if re.fullmatch(r"(?:net|ipconfig)\d+", str(key)) and value}

        if network_fields(pending) != network_fields(applied):
            errors.append("pending and applied NIC configuration differ; the running VM is not proven isolated")
        return errors

    def _wait_windows_qga(self, vmid: int, scenario_id: str, host_id: str) -> None:
        deadline = time.monotonic() + self.settings.task_timeout
        while time.monotonic() < deadline:
            try:
                answer = self._guest_exec(vmid, _WIN_QGA_PING, scenario_id=scenario_id, host_id=host_id,
                                          timeout=20)
            except (PveError, ProxmoxBackendError):
                time.sleep(self.settings.task_poll_interval)       # the agent is not up yet
                continue
            exitcode = answer.get("exitcode")
            if isinstance(exitcode, bool) or not isinstance(exitcode, int) or exitcode != 0:
                # The agent answered, but the readiness no-op did not succeed: that is not "ready".
                raise ProxmoxBackendError("windows readiness command did not exit 0; the guest is not ready")
            return
        raise ProxmoxBackendError("windows guest agent did not become ready before timeout")

    def _windows_isolation_report(self, scenario_id: str, *, vmid: int, host_id: str,
                                  config: Mapping[str, Any]) -> dict[str, Any]:
        """Fail-closed isolation evidence for one Windows VM: NIC proof from the VM's own APPLIED config and its
        pending config (exactly one e1000 NIC on vmbr991, never vmbr0, and the two must agree), plus a node-wide
        farm scan that refuses any exit node on the lab bridge.

        NOT proven here (the Lead must establish these on the real host before relying on this report): the
        host bridge's runtime IPv4/IPv6 state including link-local, and the Windows guest's own routes/IPv6.
        Unlike kali-lab, no guest-side route or IPv6 check is run."""
        report: dict[str, Any] = {"isolated": False, "checked": False, "details": [],
                                  "evidence": {"backend": "proxmox", "vmid": vmid,
                                               "deploy_mode": pve_access.WIN_TARGET_MODE}}
        details = report["details"]
        try:
            windows = self._windows_settings()
            report["evidence"]["vm_nics"] = sorted(
                key for key, value in config.items() if re.fullmatch(r"net\d+", str(key)) and value)
            bridge = self._access_bridge_report(windows)
            errors = list(bridge["errors"])
            errors += pve_access.windows_identity_errors(_description(config.get("description", "")))
            errors += self._windows_nic_evidence_errors(vmid, config, windows)
            report["evidence"]["not_verified"] = ["host bridge runtime IPv4/IPv6 (link-local)",
                                                  "guest routes and guest IPv6"]
            try:
                self._windows_farm_scan(windows)
            except ProxmoxBackendError as exc:
                errors.append(str(exc))
            if errors or not bridge["ok"]:
                report["checked"] = True
                details.extend(errors or ["access bridge is not verified"])
                return report
            status = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/current")
            report["evidence"]["vm_state"] = status.get("status", "unknown")
            if status.get("status") != "running":
                details.append("guest isolation could not be fully checked while VM is stopped")
                return report
            report["checked"] = True
            report["isolated"] = True
            return report
        except (PveError, ProxmoxBackendError, AccessError, KeyError, TypeError, ValueError) as exc:
            details.append(str(redact(str(exc))))
            return report

    def down_windows_target(self, scenario_id: str, *, host_id: str = "windows") -> dict[str, Any]:
        """Verified, idempotent teardown of the Windows VM. Works from durable records alone, so it still runs
        after windows-target mode is switched off. Proves the VM is gone from the whole node before success."""
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            return self._down_windows_locked(scenario_id, host_id, reservation_db)

    def _down_windows_locked(self, scenario_id: str, host_id: str,
                             reservation_db: sqlite3.Connection) -> dict[str, Any]:
        vmids: dict[str, set[int]] = {host_id: set()}
        held = next((row for row in _reservations(reservation_db)
                     if row["scenario_id"] == scenario_id and row["host_id"] == host_id), None)
        def refused(vmid: int | None, why: str, state: str = "refused") -> dict[str, Any]:
            # Another mode's VM (kali-lab, training, analysis) is never touched through the Windows entry.
            return {"backend": "proxmox", "scenario_id": scenario_id, "host_id": host_id, "ok": False,
                    "state": state, "refused": True,
                    "vm": {"ok": False, "state": state, "vmid": vmid, "error": why}, "error": why}

        if held is None:
            vm: dict[str, Any] = {"ok": True, "state": "no_reservation"}
        else:
            # Mode boundary, from the durable record written before the clone request: only a reservation
            # whose source is the Windows template 80000 may be removed here, in every lifecycle state.
            not_windows = pve_access.windows_reservation_errors(held)
            if not_windows:
                return refused(held["vmid"], "this host's reservation is not a windows-target VM; "
                                             "nothing was touched: " + "; ".join(not_windows))
            vmids[host_id].add(held["vmid"])
            # The VM's OWN identity, in EVERY lifecycle state (active, clone_*, creating, reconcile, deleting):
            # before any shutdown/stop/delete the VM must be this reservation's windows-target guest, or its
            # exact unconfigured provisional clone. On a conflict nothing is written, the reservation is kept
            # and the result is uncertain (manual reconciliation).
            try:
                conflict = self._windows_live_identity_errors(held)
            except (PveError, ProxmoxBackendError, KeyError, TypeError, ValueError) as exc:
                conflict = [f"the VM's identity could not be read: {redact(str(exc))}"]
            if conflict:
                return refused(held["vmid"], "the reserved VM is not proven to be this reservation's "
                                             "windows-target VM; nothing was touched and the reservation is "
                                             "kept: " + "; ".join(conflict), state="uncertain")
            down_error = None
            if held["state"] == "active":
                try:
                    self._assert_owned(held["vmid"], scenario_id, host_id)
                    vm = self._down_locked(scenario_id, vmid=held["vmid"], host_id=host_id,
                                           reservation_db=reservation_db)
                except (PveError, ProxmoxBackendError, sqlite3.Error) as exc:
                    down_error = str(redact(str(exc)))
                    vm = {"ok": False, "state": "uncertain", "vmid": held["vmid"], "error": down_error}
            else:
                # Partial lifecycles (interrupted clone or delete) are removed only with exact task proof.
                try:
                    vm = self._recover_down_locked(scenario_id, host_id, reservation_db)
                except (PveError, ProxmoxBackendError, sqlite3.Error) as exc:
                    vm = {"ok": False, "state": "uncertain", "vmid": held["vmid"], "error": str(redact(str(exc)))}
            if down_error and not vm.get("ok"):
                vm["down_error"] = down_error
        # A missing or cleared reservation proves nothing: check the farm itself before calling the VM removed.
        if vm.get("ok") is True:
            reaped = self._reap_windows_orphan(reservation_db, scenario_id, host_id)
            if reaped is not None and reaped.get("state") == "refused":
                return refused(reaped.get("vmid"), reaped["error"])
            if reaped is not None:
                vm = reaped
                vmids[host_id] |= {reaped["vmid"]} if reaped.get("ok") else set()
        if vm.get("ok") is True:
            try:
                left = self._lab_vms_left(reservation_db, scenario_id, {host_id: vmids[host_id]})
            except (PveError, ProxmoxBackendError, KeyError, TypeError, ValueError, AttributeError) as exc:
                vm = {"ok": False, "state": "uncertain",
                      "error": f"windows VM removal is not proven: {redact(str(exc))}"}
            else:
                vm = left.get(host_id, vm)
        ok = vm.get("ok") is True
        result = {"backend": "proxmox", "scenario_id": scenario_id, "host_id": host_id, "ok": ok, "vm": vm,
                  "state": "removed" if ok else "uncertain"}
        if not ok:
            result["error"] = vm.get("down_error") or vm.get("error") or "not confirmed"
        return result

    def _windows_live_identity_errors(self, held: Mapping[str, Any]) -> list[str]:
        """Why the VM a Windows reservation points at may NOT be shut down or deleted ([] = it may).

        Read-only. Allowed are exactly: (a) no such cr-range member (nothing to destroy; recovery only waits
        for task proof), (b) the unconfigured provisional clone - still carrying the reservation's exact
        pending name and no CyberRange description - which recovery removes only with clone-task and source
        fingerprint proof AND with positive proof that our own clone task created it
        (_windows_provisional_proof_errors), (c) a configured VM whose own description is the full Windows identity
        (deploy_mode=windows-target, lab_role=windows, template 80000) with this reservation's creation nonce.
        Anything else - e.g. a VM that identifies itself as a kali-lab VM - is a conflict."""
        vmid = held["vmid"]
        pool = self._get("/api2/json/pools/cr-range")
        if not isinstance(pool, Mapping) or not isinstance(pool.get("members"), list):
            return ["cr-range membership could not be read"]
        if vmid not in _pool_vmids(pool["members"]):
            return []
        config = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/config")
        if not isinstance(config, Mapping):
            return [f"configuration of VM {vmid} could not be read"]
        description = _description(config.get("description", ""))
        pending_name = held.get("provisional_name")
        if (description.get("created_by") != OWNER and isinstance(pending_name, str) and pending_name
                and config.get("name") == pending_name):
            # The pending name, tags and description are all inheritable or guessable, so they are NOT proof
            # that our clone task made this VM. Positive proof is required before anything is destroyed.
            return self._windows_provisional_proof_errors(held, config)
        try:
            nonce = json.loads(held.get("recovery_identity_json") or "").get("creation_nonce")
        except (TypeError, ValueError, AttributeError):
            nonce = None
        errors = pve_access.windows_identity_errors(description)
        if not isinstance(nonce, str) or not _NONCE_RE.fullmatch(nonce) or description.get("creation_nonce") != nonce:
            errors.append("creation nonce does not match the durable reservation")
        return errors

    def _windows_provisional_proof_errors(self, held: Mapping[str, Any],
                                          config: Mapping[str, Any]) -> list[str]:
        """Why an unconfigured VM under the pending name is NOT proven to be the product of OUR clone task
        ([] = proven). Read-only. Both must hold:

        1. The clone task whose UPID this reservation durably recorded (the answer to our clone request for
           this VMID) is a qmclone of template 80000 on this node that ended with exit status OK. A failed,
           running, unknown or unrecorded task proves nothing: PVE may have refused because another VM
           already held the VMID.
        2. The VM's disks are the template's disks: the same devices and sizes as template 80000 has now,
           each volume owned by this VMID on local-lvm, and any base it names is a base of 80000.

        local-lvm (LVM-thin) does not show a linked clone's base volume in the VM config, so on that storage
        point 2 is a layout/size match, not a read of the thin origin. That is why point 1 is mandatory."""
        vmid = held["vmid"]
        upid = held.get("clone_upid")
        if not isinstance(upid, str) or not upid:
            return ["no clone task was recorded for this reservation; the VM is not proven to be ours"]
        task = self.client.task_status(upid)
        errors: list[str] = []
        if (not isinstance(task, Mapping) or task.get("task") != "qmclone"
                or task.get("id") != str(pve_access.WIN_TEMPLATE_VMID) or task.get("node") != self.settings.node):
            errors.append("the recorded task is not a clone of the Windows template on this node")
        elif task.get("status") != "stopped" or task.get("exitstatus") != "OK":
            errors.append(f"the recorded clone task did not finish OK (status={task.get('status')!r}, "
                          f"exit={task.get('exitstatus')!r}); the VM at this VMID is not proven to be its product")
        with self.client.node_census():
            template = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{pve_access.WIN_TEMPLATE_VMID}/config",
                                 params={"current": 1})
        if not isinstance(template, Mapping) or str(template.get("template", "")) not in {"1", "True"}:
            return errors + ["the Windows template's disks could not be read for comparison"]

        def disks(source: Mapping[str, Any]) -> dict[str, str]:
            return {str(key): str(value) for key, value in source.items()
                    if re.fullmatch(r"(?:scsi|sata|ide|virtio|efidisk|tpmstate)\d+", str(key)) and value
                    and "media=cdrom" not in str(value)}

        def size(volume: str) -> str | None:
            match = re.search(r"(?:^|,)size=([0-9.]+[KMGT]?)(?:,|$)", volume)
            return match.group(1) if match else None

        ours, base = disks(config), disks(template)
        if not base or set(ours) != set(base):
            errors.append("the VM's disk devices are not the Windows template's disk devices")
            return errors
        for key, volume in ours.items():
            own = re.fullmatch(rf"local-lvm:(?:base-(\d+)-disk-\d+/)?vm-{vmid}-disk-\d+", volume.split(",")[0])
            parent = re.fullmatch(rf"local-lvm:base-{pve_access.WIN_TEMPLATE_VMID}-disk-\d+",
                                  base[key].split(",")[0])
            if (not own or not parent or (own.group(1) and int(own.group(1)) != pve_access.WIN_TEMPLATE_VMID)
                    or size(volume) is None or size(volume) != size(base[key])):
                errors.append(f"disk {key} is not a clone of the Windows template's {key}")
        return errors

    def _reap_windows_orphan(self, reservation_db: sqlite3.Connection, scenario_id: str,
                             host_id: str) -> dict[str, Any] | None:
        """Destroy an unreserved windows-target VM of this scenario host that carries this database's owner
        token. A VM of the same scenario/host that is NOT a windows-target VM (deploy_mode, lab_role and
        template 80000 in its own description) is refused and left untouched. None = nothing to destroy."""
        try:
            scan = self._scan_owned_workers(reservation_db, scenario_id=scenario_id)
            left = [worker for worker in scan["owned"] + scan["reserved"] if worker["host_id"] == host_id]
            for worker in left:
                config = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{worker['vmid']}/config")
                not_windows = pve_access.windows_identity_errors(_description(config.get("description", "")))
                if not_windows:
                    return {"ok": False, "state": "refused", "vmid": worker["vmid"],
                            "error": f"VM {worker['vmid']} of this scenario host is not a windows-target VM "
                                     "and was not touched: " + "; ".join(not_windows)}
                if worker["reserved"] or not worker["ours"]:
                    return {"ok": False, "state": "uncertain", "vmid": worker["vmid"],
                            "error": f"VM {worker['vmid']} of this host still exists and was not touched"}
            outcome = self._reap_locked(left)
        except (PveError, ProxmoxBackendError, KeyError, TypeError, ValueError, AttributeError) as exc:
            return {"ok": False, "state": "uncertain",
                    "error": f"windows VM removal is not proven: {redact(str(exc))}"}
        if outcome["errors"]:
            return {"ok": False, "state": "uncertain", **outcome["errors"][0]}
        if outcome["reaped"]:
            return {"ok": True, "state": "removed", "vmid": outcome["reaped"][0], "recovered_orphan": True}
        return None

    def windows_health(self, scenario_id: str, *, vmid: int, host_id: str = "windows") -> dict[str, Any]:
        """Safe, read-only QGA health of a windows-target VM: guest agent reachable, OS version and hostname.

        Honesty (B4 design 5/6): a booted VM that answers QGA proves OS readiness ONLY. It does NOT prove any
        exploit, AD/domain, Horizon, or vulnerability step; those stay NOT_TESTED / needs-VM / not-reproducible.
        Never runs destructive or privileged actions."""
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        result: dict[str, Any] = {"backend": "proxmox", "deploy_mode": pve_access.WIN_TARGET_MODE,
                                  "vmid": vmid, "host_id": host_id, "qga_reachable": False, "checks": [],
                                  "evidence": {},
                                  "note": "VM boot/QGA readiness is not exploit, AD, Horizon, or vulnerability success"}
        try:
            with _placement_lock(self.settings.reservation_db) as reservation_db:
                held = _reservation(reservation_db, vmid)
                if (held is None or held["scenario_id"] != scenario_id or held["host_id"] != host_id
                        or held["state"] != "active"):
                    result["error"] = "windows health requires its matching active durable reservation"
                    return result
                self._windows_settings()
                owned = self._assert_owned(vmid, scenario_id, host_id)
                not_windows = (pve_access.windows_reservation_errors(held)
                               + pve_access.windows_identity_errors(_description(owned.get("description", ""))))
                if not_windows:
                    # Never run a Windows command in another mode's VM (kali-lab, training, analysis).
                    result["error"] = "not a windows-target VM: " + "; ".join(not_windows)
                    return result
                isolation = self.isolation_report(scenario_id, vmid=vmid, host_id=host_id,
                                                  reservation_db=reservation_db)
                result["isolation"] = isolation
                if not isolation.get("checked") or not isolation.get("isolated"):
                    result["error"] = "windows health requires verified isolation"
                    return result
                status = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/current")
                result["evidence"]["vm_state"] = status.get("status", "unknown")
                if status.get("status") != "running":
                    result["checks"].append({"id": "vm-running", "status": "FAIL",
                                             "observed": status.get("status", "unknown")})
                    return result
                result["checks"].append({"id": "vm-running", "status": "PASS", "observed": "running"})
                ping = self._guest_exec(vmid, _WIN_QGA_PING, scenario_id=scenario_id, host_id=host_id, timeout=30)
                result["qga_reachable"] = int(ping.get("exitcode", 1)) == 0
                result["checks"].append({"id": "qga-reachable",
                                         "status": "PASS" if result["qga_reachable"] else "FAIL",
                                         "observed": f"exitcode={ping.get('exitcode')}"})
                if result["qga_reachable"]:
                    for check_id, command in (("os-version", ["cmd.exe", "/c", "ver"]),
                                              ("hostname", ["cmd.exe", "/c", "hostname"])):
                        out = self._guest_exec(vmid, command, scenario_id=scenario_id, host_id=host_id, timeout=30)
                        observed = (out.get("stdout") or "").strip()[:200]
                        ok = int(out.get("exitcode", 1)) == 0 and bool(observed)
                        result["evidence"][check_id] = observed
                        result["checks"].append({"id": check_id, "status": "PASS" if ok else "NOT_TESTED",
                                                 "observed": observed if ok else "guest did not return output"})
        except (PveError, ProxmoxBackendError, AccessError, KeyError, TypeError, ValueError, sqlite3.Error) as exc:
            result["error"] = str(redact(str(exc)))
        return result

    def windows_health_by_host(self, scenario_id: str, *, host_id: str = "windows") -> dict[str, Any]:
        """Resolve the active windows-target VMID for (scenario, host) from the reservation DB, then run the
        read-only QGA health. The VMID never comes from a caller/UI."""
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            held = next((row for row in _reservations(reservation_db)
                         if row["scenario_id"] == scenario_id and row["host_id"] == host_id
                         and row["state"] == "active"), None)
        if held is None:
            return {"backend": "proxmox", "deploy_mode": pve_access.WIN_TARGET_MODE, "host_id": host_id,
                    "qga_reachable": False, "checks": [],
                    "error": "no active windows-target reservation for this host"}
        return self.windows_health(scenario_id, vmid=held["vmid"], host_id=host_id)

    def _bastion_exec(self, command: list[str], purpose: str, timeout: float = 30) -> str:
        """Run one allowlisted bastion command via QGA; returns stdout or raises."""
        path = f"/api2/json/nodes/pve4-bbf/qemu/{pve_access.BASTION_VMID}/agent"
        response = _data(self.client.bastion_write(f"{path}/exec", data={"command": list(command)},
                                                   purpose=purpose))
        pid = int(response.get("pid", 0)) if isinstance(response, Mapping) else 0
        if pid <= 0:
            raise ProxmoxBackendError(f"bastion command did not start: {purpose}")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = _data(self.client.request("GET", f"{path}/exec-status", params={"pid": pid},
                                               purpose=f"poll: {purpose}"))
            if isinstance(result, Mapping) and result.get("exited"):
                if int(result.get("exitcode", 1)) != 0:
                    raise ProxmoxBackendError(f"bastion command failed: {purpose}")
                return str(result.get("out-data", "") or "")
            time.sleep(self.settings.task_poll_interval)
        raise ProxmoxBackendError(f"bastion command exceeded timeout: {purpose}")

    def _bastion_keyed_ips(self) -> set[str]:
        """Every address ANY instance's bastion key file still permits (farm-global, read-only)."""
        self.client.access = self.client.access or self._access
        return pve_access.permitopen_ips(self._bastion_exec(list(pve_access.BASTION_KEYS_COMMAND),
                                                            "list all bastion keys"))

    def _farm_used_access_ips(self, access: AccessSettings) -> set[str]:
        """Live farm evidence, independent of any one reservation DB: the access IP of every cr-range
        worker (any instance) plus every address any bastion key still opens."""
        used = set(self._bastion_keyed_ips())
        pool = self._get("/api2/json/pools/cr-range")
        for member in sorted(_pool_vmids(pool.get("members", []) if isinstance(pool, Mapping) else [])):
            if member < 900100 or member in PROTECTED_VMIDS:
                continue
            config = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{member}/config")
            access_ip = _description(config.get("description", "")).get("access_ip")
            match = re.fullmatch(r"ip=(\d{1,3}(?:\.\d{1,3}){3})/\d{1,2}", str(config.get("ipconfig0", "")))
            for candidate in (access_ip, match.group(1) if match else None):
                if isinstance(candidate, str):
                    used.add(candidate)
        return used

    def _sync_bastion(self, reservation_db: sqlite3.Connection, access: AccessSettings) -> None:
        """Rewrite ONLY this instance's bastion key file, confirm it by checksum, then release exactly
        the addresses that no bastion key of any instance still opens."""
        if self.settings.mode == "dry-run":
            return
        owner = pve_access.instance_owner(reservation_db)
        reserved = {(row["vmid"], row["scenario_id"], row["host_id"]) for row in _reservations(reservation_db)}
        for lease in pve_access.leases(reservation_db):
            if lease["state"] == "active" and (lease["vmid"], lease["scenario_id"], lease["host_id"]) not in reserved:
                pve_access.mark_revoke_pending(reservation_db, lease["vmid"])   # worker reaped elsewhere
        content = pve_access.render_bastion_authorized_keys(pve_access.leases(reservation_db), owner)
        self.client.bastion_write(f"/api2/json/nodes/pve4-bbf/qemu/{pve_access.BASTION_VMID}/agent/file-write",
                                  data={"file": pve_access.bastion_staging_file(owner), "content": content},
                                  purpose="stage this instance's bastion key file")
        for command in pve_access.bastion_install_commands(owner):
            self._bastion_exec(command, "install this instance's bastion key file")
        readback = pve_access.bastion_readback_commands(owner)
        checksum = self._bastion_exec(readback["checksum"], "confirm bastion key file").split()
        if not checksum or checksum[0] != hashlib.sha256(content.encode("utf-8")).hexdigest():
            raise ProxmoxBackendError("bastion key file readback does not match; revocation not confirmed")
        # sshd reads keys as cr-keys: an unreadable file would make every login fail while deploy succeeds.
        if self._bastion_exec(readback["mode"], "confirm bastion key file mode").strip() != pve_access.BASTION_KEYS_MODE:
            raise ProxmoxBackendError("bastion key file is not 0644 root:root; sshd could not read it")
        still_keyed = self._bastion_keyed_ips()
        for lease in pve_access.leases(reservation_db):
            if (lease["state"] == "revoke_pending" and not any(item[0] == lease["vmid"] for item in reserved)
                    and lease["ip"] not in still_keyed):
                pve_access.delete_lease(reservation_db, lease["vmid"], access)
        pve_access.prune_registry(reservation_db, access,
                                  confirmed_absent=set(access.pool()) - still_keyed)

    def _revoke_lease(self, reservation_db: sqlite3.Connection, vmid: int,
                      access: AccessSettings | None = None) -> dict[str, Any]:
        pve_access.mark_revoke_pending(reservation_db, vmid)
        try:
            self._sync_bastion(reservation_db, access or self._training_settings())
            return {"bastion_synced": True}
        except (PveError, ProxmoxBackendError, AccessError) as exc:
            # The IP stays reserved (revoke_pending) so it can never be handed to another student
            # while the bastion might still route the old key to it.
            return {"bastion_synced": False, "error": str(redact(str(exc)))[:300]}

    def _finish_revocation(self, reservation_db: sqlite3.Connection, vmid: int,
                           revocation: dict[str, Any]) -> dict[str, Any]:
        if not revocation.get("bastion_synced"):
            revocation = self._revoke_lease(reservation_db, vmid)
        self._drop_lease_if_worker_gone(reservation_db, vmid, revocation)
        return revocation

    def _drop_lease_if_worker_gone(self, reservation_db: sqlite3.Connection, vmid: int,
                                   revocation: dict[str, Any]) -> None:
        # An address is reusable only when the bastion CONFIRMED it forgot the key AND no worker
        # (reserved, possibly an orphan awaiting reconciliation) can still hold it on the bridge.
        if (revocation.get("bastion_synced") and self._access is not None
                and _reservation(reservation_db, vmid) is None
                and pve_access.lease_for(reservation_db, vmid) is not None):
            pve_access.delete_lease(reservation_db, vmid, self._access)
        revocation["lease_released"] = pve_access.lease_for(reservation_db, vmid) is None

    def _release_lease(self, reservation_db: sqlite3.Connection, vmid: int, *, bastion_published: bool,
                       access: AccessSettings | None = None) -> dict[str, Any] | None:
        if pve_access.lease_for(reservation_db, vmid) is None:
            return None
        if not bastion_published:
            # The bastion never received this key; only the address itself still needs care.
            pve_access.mark_revoke_pending(reservation_db, vmid)
            revocation: dict[str, Any] = {"bastion_synced": True, "bastion_had_key": False}
            self._drop_lease_if_worker_gone(reservation_db, vmid, revocation)
            return revocation
        return self._finish_revocation(reservation_db, vmid, self._revoke_lease(reservation_db, vmid, access))

    def down(self, scenario_id: str, *, vmid: int, host_id: str = "worker") -> dict[str, Any]:
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            return self._down_locked(scenario_id, vmid=vmid, host_id=host_id,
                                     reservation_db=reservation_db)

    def recover_down(self, scenario_id: str, *, host_id: str = "worker") -> dict[str, Any]:
        """Recover only a scenario reservation whose exact clone task and VM identity are provable."""
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            return self._recover_down_locked(scenario_id, host_id, reservation_db)

    def _recover_down_locked(self, scenario_id: str, host_id: str,
                             reservation_db: sqlite3.Connection) -> dict[str, Any]:
        scenario_rows = [held for held in _reservations(reservation_db)
                         if held["scenario_id"] == scenario_id]
        matches = [held for held in scenario_rows if held["host_id"] == host_id]
        if not matches:
            if scenario_rows:
                return {"found": True, "ok": False, "state": "uncertain",
                        "error": "scenario reservation belongs to a different host; reservation retained"}
            # No reservation is not proof that nothing runs: check the farm for an owned
            # worker of this scenario before anyone reports the scenario stopped.
            return self._recover_unreserved_locked(scenario_id, host_id, reservation_db)
        if len(matches) != 1:
            return {"found": True, "ok": False, "state": "uncertain",
                    "error": "multiple matching PVE reservations require manual reconciliation"}
        held = matches[0]
        vmid = held["vmid"]
        if not 900100 <= vmid <= 900999 or vmid in PROTECTED_VMIDS:
            return {"found": True, "ok": False, "state": "uncertain",
                    "error": "reserved VMID is outside the owned worker range; reservation retained"}
        # Once a destroy UPID is durable, it is the authoritative lifecycle
        # identity regardless of a later crash-state rewrite (for example,
        # cleanup exception handling changing `deleting` to `reconcile`).
        # Always resume this exact task before considering any clone cleanup;
        # otherwise recovery could submit a second DELETE while qmdestroy runs.
        delete_upid = held.get("delete_upid")
        if delete_upid is not None:
            if not isinstance(delete_upid, str) or not delete_upid:
                return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                        "error": "delete task identity is invalid; reservation retained for manual reconciliation"}
            try:
                self._wait_exact_delete_upid(delete_upid, vmid)
                _clear_reservation(reservation_db, scenario_id=scenario_id,
                                   host_id=host_id, vmid=vmid)
                return {"found": True, "ok": True, "state": "removed", "vmid": vmid,
                        "recovered_deleted": True, "delete_upid": delete_upid}
            except (PveError, ProxmoxBackendError, sqlite3.Error, TypeError, ValueError) as exc:
                return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                        "error": f"deleting reservation is not proven absent ({type(exc).__name__}); reservation retained"}
        delete_intent = held.get("delete_intent")
        if delete_intent == "pending" or (
                delete_intent is None and held.get("state") in {"deleting", "reconcile"}):
            return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                    "error": "a delete may have been sent without a durable UPID; reservation retained for manual reconciliation"}
        if delete_intent not in {None, "not_requested"}:
            return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                    "error": "reservation delete intent is invalid; reservation retained for manual reconciliation"}
        if held.get("state") not in {"active", "clone_requested", "cloning", "clone_complete",
                                      "creating", "reconcile", "deleting"}:
            return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                    "error": "reservation lifecycle state is not recoverable; reservation retained"}
        active_probe = _active_probe_for_worker(reservation_db, vmid)
        if active_probe:
            return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                    "error": "worker has an unresolved probe operation; reservation retained"}
        try:
            identity, source_metadata = _reservation_recovery_identity(held, scenario_id, host_id)
        except ProxmoxBackendError as exc:
            return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                    "error": f"{exc}; reservation retained for manual reconciliation"}
        nonce = identity["creation_nonce"]
        pending_name = held["provisional_name"]
        upid = held.get("clone_upid")
        if not isinstance(upid, str) or not upid:
            return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                    "error": "clone task identity was not durably recorded; reservation retained for manual reconciliation"}
        try:
            task = self.client.task_status(upid)
        except (PveError, ProxmoxBackendError, TypeError, ValueError) as exc:
            return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                    "error": f"clone task or template identity could not be verified ({type(exc).__name__}); reservation retained"}
        if (not isinstance(task, Mapping) or task.get("status") != "stopped"
                or not isinstance(task.get("exitstatus"), str) or not task.get("exitstatus")):
            return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                    "error": "clone task is still running or has no terminal proof; reservation retained"}
        if task.get("task") != "qmclone" or task.get("id") != str(identity["template_vmid"]) or task.get("node") != self.settings.node:
            return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                    "error": "persisted task is not the expected clone from its template; reservation retained"}

        try:
            pool = _data(self.client.request("GET", "/api2/json/pools/cr-range",
                                             purpose="reconcile reserved worker pool membership"))
            if not isinstance(pool, Mapping) or vmid not in _pool_vmids(pool.get("members", [])):
                return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                        "error": "reserved VM is not proven as a cr-range member; reservation retained"}
            config = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/config")
        except (PveError, ProxmoxBackendError) as exc:
            return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                    "error": f"reserved VM identity could not be read ({type(exc).__name__}); reservation retained"}

        # Once task completion and reservation identity are proven, prefer the normal
        # owned-worker cleanup path. It rechecks pool, tags, description, and probe state.
        try:
            self._assert_owned(vmid, scenario_id, host_id)
        except (PveError, ProxmoxBackendError):
            expected_source = all(source_metadata.get(key) for key in
                                  ("source_sha256", "source_commit", "host_id"))
            if config.get("name") != pending_name or not expected_source:
                return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                        "error": "reserved VM is neither the exact provisional clone nor an owned worker; reservation retained"}
            try:
                _persist_reservation(reservation_db, scenario_id=scenario_id, host_id=host_id,
                                     vmid=vmid, state="deleting", delete_intent="pending")
                deleted = self.client.delete_creating_clone(vmid, pending_name=pending_name,
                                                             source_metadata=source_metadata,
                                                             creation_nonce=nonce)
                if isinstance(deleted, Mapping) and deleted.get("absent") is True:
                    return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                            "error": "provisional clone disappeared before verified deletion; reservation retained"}
                payload = _data(deleted)
                if not (isinstance(payload, str) and payload.startswith("UPID:")):
                    return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                            "error": "PVE did not confirm provisional clone deletion; reservation retained"}

                def record_delete_task(upid: str) -> None:
                    _persist_reservation(reservation_db, scenario_id=scenario_id, host_id=host_id,
                                         vmid=vmid, state="deleting", delete_upid=upid,
                                         delete_intent="pending")

                self._await_delete_task(deleted, vmid, on_upid=record_delete_task)
                _clear_reservation(reservation_db, scenario_id=scenario_id,
                                   host_id=host_id, vmid=vmid)
                return {"found": True, "ok": True, "state": "removed", "vmid": vmid,
                        "recovered_provisional": True}
            except (PveError, ProxmoxBackendError, sqlite3.Error) as exc:
                return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                        "error": f"provisional cleanup was not confirmed ({type(exc).__name__}); reservation retained"}

        # A fully configured owned worker could only follow a successful clone task.
        if task.get("exitstatus") != "OK":
            return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                    "error": "owned VM has a non-success clone task result; reservation retained"}
        description = _description(config.get("description", ""))
        if description.get("creation_nonce") != nonce:
            return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                    "error": "owned worker creation nonce does not match reservation; reservation retained"}
        try:
            result = self._down_locked(scenario_id, vmid=vmid, host_id=host_id,
                                       reservation_db=reservation_db, creation_nonce=nonce)
        except (PveError, ProxmoxBackendError, sqlite3.Error) as exc:
            return {"found": True, "ok": False, "state": "uncertain", "vmid": vmid,
                    "error": f"owned worker cleanup was not confirmed ({type(exc).__name__}); reservation retained"}
        return {"found": True, **result, "recovered_owned": True}

    def _recover_unreserved_locked(self, scenario_id: str, host_id: str,
                                   reservation_db: sqlite3.Connection) -> dict[str, Any]:
        try:
            scan = self._scan_owned_workers(reservation_db, scenario_id=scenario_id)
        except (PveError, ProxmoxBackendError, sqlite3.Error) as exc:
            return {"found": True, "ok": False, "state": "uncertain",
                    "error": f"farm could not be checked for an unreserved worker ({type(exc).__name__}); "
                             "scenario is not reported stopped"}
        workers = scan["owned"]
        if not workers:
            return {"found": False, "ok": True, "state": "not_found"}
        foreign = [w for w in workers if not w["ours"] or w["host_id"] != host_id]
        if foreign:
            return {"found": True, "ok": False, "state": "uncertain",
                    "vmid": foreign[0]["vmid"],
                    "error": "a worker for this scenario runs without a reservation in this instance and was "
                             "not created by it; it was not touched and the scenario is not reported stopped"}
        outcome = self._reap_locked(workers)
        if outcome["errors"]:
            return {"found": True, "ok": False, "state": "uncertain", "vmid": outcome["errors"][0]["vmid"],
                    "error": f"unreserved owned worker cleanup was not confirmed: {outcome['errors'][0]['error']}"}
        return {"found": True, "ok": True, "state": "removed", "vmid": workers[0]["vmid"],
                "recovered_orphan": True, "reaped": outcome["reaped"]}

    def _scan_owned_workers(self, reservation_db: sqlite3.Connection, *,
                            scenario_id: str | None = None) -> dict[str, Any]:
        """Read-only census of cr-range workers that carry full CyberRange worker ownership.

        `ours` means the worker's description carries this reservation database's owner
        token; `reserved` means this database still holds a reservation for that VMID.
        """
        owner_token = _reservation_owner(reservation_db)
        reserved = {held["vmid"] for held in _reservations(reservation_db)}
        pool = self._get("/api2/json/pools/cr-range")
        if not isinstance(pool, Mapping):
            raise ProxmoxBackendError("cr-range pool membership could not be read")
        owned: list[dict[str, Any]] = []
        unowned: list[int] = []
        for vmid in sorted(_pool_vmids(pool.get("members", []))):
            if not 900100 <= vmid <= 900999 or vmid in PROTECTED_VMIDS:
                continue
            config = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/config")
            tags = set(filter(None, str(config.get("tags", "")).split(";")))
            description = _description(config.get("description", ""))
            vm_scenario, vm_host = description.get("scenario_id"), description.get("host_id")
            nonce = description.get("creation_nonce")
            if (description.get("created_by") != OWNER or description.get("role") != "worker"
                    or not template_identity_ok(description)
                    or description.get("backend_instance") != _BACKEND_INSTANCE
                    or not isinstance(vm_scenario, str) or not _ID_RE.fullmatch(vm_scenario)
                    or not isinstance(vm_host, str) or not _ID_RE.fullmatch(vm_host)
                    or not isinstance(nonce, str) or not _NONCE_RE.fullmatch(nonce)
                    or not {OWNER, "cr-role-worker", f"cr-inst-{_BACKEND_INSTANCE}",
                            f"cr-scn-{_pve_vm_name_id(vm_scenario[:20])}"}.issubset(tags)):
                unowned.append(vmid)
                continue
            if scenario_id is not None and vm_scenario != scenario_id:
                continue
            owned.append({"vmid": vmid, "scenario_id": vm_scenario, "host_id": vm_host,
                          "creation_nonce": nonce, "reserved": vmid in reserved,
                          "ours": description.get("reservation_owner") == owner_token})
        return {"owned": [w for w in owned if not w["reserved"]],
                "reserved": [w for w in owned if w["reserved"]], "unowned": unowned}

    def _reap_locked(self, workers: list[dict[str, Any]]) -> dict[str, Any]:
        reaped: list[int] = []
        errors: list[dict[str, Any]] = []
        for worker in workers:
            vmid = worker["vmid"]
            if worker["reserved"] or not worker["ours"]:
                continue
            try:
                # Bound every step to the nonce read during the scan: a VM recreated at the same
                # VMID in between carries a new nonce, so shutdown and delete both refuse it.
                self._shutdown_and_destroy_owned(vmid, worker["scenario_id"], worker["host_id"],
                                                 creation_nonce=worker["creation_nonce"])
                reaped.append(vmid)
            except (PveError, ProxmoxBackendError) as exc:
                errors.append({"vmid": vmid, "error": str(redact(str(exc)))})
        return {"reaped": reaped, "errors": errors}

    def reap_orphans(self, *, apply: bool = False) -> dict[str, Any]:
        """Find, and with apply=True destroy, owned workers that no reservation holds.

        Only workers created through this reservation database are reaped. Workers of
        other API instances, legacy workers without an owner token, and any VM without
        full ownership proof are only reported.
        """
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            scan = self._scan_owned_workers(reservation_db)
            orphans = [w for w in scan["owned"] if w["ours"]]
            report: dict[str, Any] = {
                "apply": apply, "orphans": orphans,
                "not_ours": [w for w in scan["owned"] if not w["ours"]],
                "reserved": [w["vmid"] for w in scan["reserved"]],
                "unowned": scan["unowned"], "reaped": [], "errors": []}
            if apply and orphans:
                outcome = self._reap_locked(orphans)
                report.update(reaped=outcome["reaped"], errors=outcome["errors"])
            report["ok"] = not report["errors"]
            return report

    def _down_locked(self, scenario_id: str, *, vmid: int, host_id: str,
                     reservation_db: sqlite3.Connection,
                     creation_nonce: str | None = None) -> dict[str, Any]:
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        held = _reservation(reservation_db, vmid)
        if (held is None or held["scenario_id"] != scenario_id or held["host_id"] != host_id
                or held["vmid"] != vmid
                or held["state"] not in {"active", "clone_requested", "cloning", "clone_complete",
                                         "creating", "reconcile", "deleting"}):
            raise ProxmoxBackendError("matching durable worker reservation is required for down")
        active_probe = _active_probe_for_worker(reservation_db, vmid)
        if active_probe:
            raise ProxmoxBackendError(
                f"worker down is blocked by {active_probe['state']} probe operation {active_probe['operation_id']}"
            )
        identity, _ = _reservation_recovery_identity(held, scenario_id, host_id)
        expected_nonce = identity["creation_nonce"]
        if creation_nonce is not None and creation_nonce != expected_nonce:
            raise ProxmoxBackendError("worker creation nonce does not match the durable reservation")
        # Reservation state alone is never authority to delete. Prove this is the exact
        # owned worker before advancing even a stale/partial lifecycle row to deleting.
        config = self._assert_owned(vmid, scenario_id, host_id)
        if _description(config.get("description", "")).get("creation_nonce") != expected_nonce:
            raise ProxmoxBackendError("worker creation nonce does not match the durable reservation")
        _persist_reservation(reservation_db, scenario_id=scenario_id, host_id=host_id,
                             vmid=vmid, state="deleting")
        access_revocation = None
        if pve_access.lease_for(reservation_db, vmid) is not None:
            # Cut the student off at the bastion before anything else in teardown.
            access_revocation = self._revoke_lease(reservation_db, vmid)
        config = self._assert_owned(vmid, scenario_id, host_id)
        if _description(config.get("description", "")).get("creation_nonce") != expected_nonce:
            raise ProxmoxBackendError("worker creation nonce changed before shutdown")
        compose_cleanup: dict[str, Any]
        try:
            lab_role = _description(config.get("description", "")).get("lab_role")
            if lab_role == pve_access.ROLE_ATTACKER:
                compose_cleanup = {"exitcode": 0, "stdout": "", "stderr": "", "skipped": "Kali VM runs no Compose project"}
            elif lab_role == pve_access.WIN_ROLE:
                compose_cleanup = {"exitcode": 0, "stdout": "", "stderr": "", "skipped": "Windows VM runs no Compose project"}
            else:
                compose_cleanup = self._guest_exec(
                    vmid, _compose_command(scenario_id, "down", "--volumes", "--remove-orphans"),
                    scenario_id=scenario_id, host_id=host_id, timeout=240)
            if int(compose_cleanup.get("exitcode", 1)) != 0:
                compose_cleanup["cleanup_error"] = "guest Compose down returned a nonzero exit code"
        except (PveError, ProxmoxBackendError) as exc:
            compose_cleanup = {"exitcode": 127, "stdout": "", "stderr": str(redact(str(exc))),
                               "cleanup_error": "guest Compose cleanup failed; continuing with owned VM shutdown"}

        def record_delete_task(upid: str) -> None:
            _persist_reservation(reservation_db, scenario_id=scenario_id, host_id=host_id,
                                 vmid=vmid, state="deleting", delete_upid=upid,
                                 delete_intent="pending")

        def record_delete_intent() -> None:
            _persist_reservation(reservation_db, scenario_id=scenario_id, host_id=host_id,
                                 vmid=vmid, state="deleting", delete_intent="pending")

        self._shutdown_and_destroy_owned(vmid, scenario_id, host_id,
                                         creation_nonce=expected_nonce,
                                         on_delete_intent=record_delete_intent,
                                         on_delete_task=record_delete_task)
        # Keep terminal operation IDs as durable tombstones so a late duplicate
        # start cannot reuse one after this worker is destroyed and recreated.
        _clear_reservation(reservation_db, scenario_id=scenario_id, host_id=host_id, vmid=vmid)
        removed = {"backend": "proxmox", "scenario_id": scenario_id, "vmid": vmid, "state": "removed", "ok": True,
                   "compose_cleanup": compose_cleanup}
        if access_revocation is not None:
            removed["access_revocation"] = self._finish_revocation(reservation_db, vmid, access_revocation)
        return removed

    def _next_vmid(self, exclude: set[int] | frozenset[int] = frozenset()) -> int:
        for vmid in range(900100, 901000):
            if vmid in PROTECTED_VMIDS or vmid in exclude:
                continue
            try:
                result = self._get("/api2/json/cluster/nextid", params={"vmid": vmid})
                if int(result) == vmid:
                    return vmid
            except PveError as exc:
                if "already exists" in str(exc).lower():
                    continue
                raise
        raise ProxmoxBackendError("no unoccupied worker VMID available in 900100–900999")

    def _assert_owned(self, vmid: int, scenario_id: str, host_id: str) -> dict[str, Any]:
        if isinstance(vmid, bool) or not isinstance(vmid, int) or not 900100 <= vmid <= 900999 or vmid in PROTECTED_VMIDS:
            raise ProxmoxBackendError("VMID is outside the product worker range")
        pool = self._get("/api2/json/pools/cr-range")
        members = _pool_vmids(pool.get("members", []))
        if vmid not in members:
            raise ProxmoxBackendError("VM is not a member of cr-range")
        config = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/config")
        tags = set(filter(None, str(config.get("tags", "")).split(";")))
        description = _description(config.get("description", ""))
        if OWNER not in tags or f"cr-scn-{_pve_vm_name_id(scenario_id[:20])}" not in tags or "cr-role-worker" not in tags:
            raise ProxmoxBackendError("VM ownership tags do not match the requested scenario")
        if (description.get("created_by") != OWNER or description.get("scenario_id") != scenario_id
                or description.get("host_id") != host_id or description.get("role") != "worker"
                or not template_identity_ok(description) or description.get("backend_instance") != _BACKEND_INSTANCE):
            raise ProxmoxBackendError("VM ownership description does not match backend identity")
        return config

    def _await_delete_task(self, response: Any, vmid: int,
                           *, on_upid: Any | None = None) -> None:
        payload = _data(response)
        upid = payload if isinstance(payload, str) else payload.get("upid") if isinstance(payload, Mapping) else None
        if not isinstance(upid, str) or not upid.startswith("UPID:"):
            raise ProxmoxBackendError("PVE delete response has no task UPID; reservation retained")
        if on_upid is not None:
            on_upid(upid)
        self._wait_exact_delete_upid(upid, vmid)

    def _wait_exact_delete_upid(self, upid: str, vmid: int) -> None:
        wait_exact = getattr(self.client, "wait_task_exact", None)
        if not callable(wait_exact):
            raise ProxmoxBackendError("PVE client cannot verify exact delete task; reservation retained")
        terminal = _data(wait_exact(upid, task="qmdestroy", task_id=str(vmid)))
        if (not isinstance(terminal, Mapping) or terminal.get("status") != "stopped"
                or terminal.get("exitstatus") != "OK"):
            raise ProxmoxBackendError("PVE delete task has no successful terminal proof; reservation retained")
        self._verify_worker_absent(vmid)

    def _verify_worker_absent(self, vmid: int) -> None:
        pool = self._get("/api2/json/pools/cr-range")
        if not isinstance(pool, Mapping) or vmid in _pool_vmids(pool.get("members", [])):
            raise ProxmoxBackendError("worker is still in cr-range or pool absence is unknown")
        try:
            available = self._get("/api2/json/cluster/nextid", params={"vmid": vmid})
        except (PveError, ProxmoxBackendError, TypeError, ValueError):
            raise ProxmoxBackendError("PVE could not confirm the worker VMID is free") from None
        if isinstance(available, int) and not isinstance(available, bool):
            available_vmid = available
        elif isinstance(available, str) and re.fullmatch(r"900[1-9]\d{2}", available):
            available_vmid = int(available)
        else:
            raise ProxmoxBackendError("PVE returned an invalid free-VMID result")
        if available_vmid != vmid:
            raise ProxmoxBackendError("PVE does not confirm the worker VMID is free")

    def _destroy_owned(self, vmid: int, scenario_id: str, host_id: str,
                       *, creation_nonce: str,
                       on_delete_intent: Any | None = None,
                       on_delete_task: Any | None = None) -> None:
        config = self._assert_owned(vmid, scenario_id, host_id)
        if _description(config.get("description", "")).get("creation_nonce") != creation_nonce:
            raise ProxmoxBackendError("worker creation nonce does not match the durable reservation")
        status = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/current")
        if status.get("status") != "stopped":
            raise ProxmoxBackendError("refusing worker deletion until the owned VM is stopped")
        if on_delete_intent is not None:
            on_delete_intent()
        response = self.client.delete_owned_vmid(vmid, scenario_id=scenario_id, host_id=host_id,
                                                 backend_instance=_BACKEND_INSTANCE,
                                                 creation_nonce=creation_nonce)
        self._await_delete_task(response, vmid, on_upid=on_delete_task)

    def _shutdown_and_destroy_owned(self, vmid: int, scenario_id: str, host_id: str,
                                    *, creation_nonce: str,
                                    on_delete_intent: Any | None = None,
                                    on_delete_task: Any | None = None) -> None:
        config = self._assert_owned(vmid, scenario_id, host_id)
        if _description(config.get("description", "")).get("creation_nonce") != creation_nonce:
            raise ProxmoxBackendError("worker creation nonce does not match the durable reservation")
        status = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/current")
        if status.get("status") == "running":
            # Graceful first; PVE forces the stop after a fixed bound so teardown cannot hang
            # or return while the worker keeps running.
            self._owned_write("POST", f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/shutdown",
                              {"forceStop": 1, "timeout": _SHUTDOWN_FORCE_AFTER_SECONDS},
                              scenario_id, host_id, "shutdown owned worker (forced after bound)")
            self._wait_stopped(vmid)
        elif status.get("status") != "stopped":
            raise ProxmoxBackendError("worker state is not safe for deletion")
        self._destroy_owned(vmid, scenario_id, host_id, creation_nonce=creation_nonce,
                            on_delete_intent=on_delete_intent,
                            on_delete_task=on_delete_task)

    def _wait_qga(self, vmid: int, scenario_id: str, host_id: str) -> None:
        deadline = time.monotonic() + self.settings.task_timeout
        while time.monotonic() < deadline:
            try:
                self._guest_exec(vmid, ["/bin/true"], scenario_id=scenario_id, host_id=host_id, timeout=20)
                return
            except PveError:
                time.sleep(self.settings.task_poll_interval)
        raise ProxmoxBackendError("guest agent did not become ready before timeout")

    def guest_exec(self, scenario_id: str, *, vmid: int, host_id: str,
                   command: list[str], timeout: int = 60,
                   require_isolation: bool = True) -> dict[str, Any]:
        """Run a bounded command through QGA after rechecking worker ownership."""
        scenario_id = _safe_id(scenario_id, "scenario id")
        host_id = _safe_id(host_id, "host id")
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            held = _reservation(reservation_db, vmid)
            if (held is None or held["scenario_id"] != scenario_id or held["host_id"] != host_id
                    or held["vmid"] != vmid or held["state"] != "active"):
                raise ProxmoxBackendError("public guest command requires its matching active durable reservation")
            self._assert_owned(vmid, scenario_id, host_id)
            if require_isolation:
                isolation = self.isolation_report(scenario_id, vmid=vmid, host_id=host_id,
                                                  reservation_db=reservation_db)
                if not isolation.get("checked") or not isolation.get("isolated"):
                    raise ProxmoxBackendError("guest command requires verified worker isolation")
            return self._guest_exec(vmid, command, scenario_id=scenario_id,
                                    host_id=host_id, timeout=timeout)

    @staticmethod
    def _probe_operation_id(operation_id: str) -> str:
        if not isinstance(operation_id, str) or not re.fullmatch(r"[a-f0-9]{32}", operation_id):
            raise ProxmoxBackendError("probe operation id must be 32 lowercase hexadecimal characters")
        return operation_id

    @staticmethod
    def _parse_supervisor_result(result: Mapping[str, Any]) -> dict[str, Any]:
        output = str(result.get("stdout", ""))
        fields: dict[str, str] = {}
        for line in output.splitlines():
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key in fields:
                raise ProxmoxBackendError("probe supervisor returned duplicate fields")
            fields[key] = value
        state = fields.get("state")
        if state not in {"starting", "running", "cancel_requested", "uncertain", *_PROBE_TERMINAL_STATES}:
            raise ProxmoxBackendError("probe supervisor returned an invalid operation state")
        absent_text = fields.get("resource_absent")
        if absent_text not in {"true", "false"}:
            raise ProxmoxBackendError("probe supervisor did not confirm resource state")
        parsed: dict[str, Any] = {"state": state, "resource_absent": absent_text == "true"}
        if "exitcode" in fields:
            if not re.fullmatch(r"-?\d{1,4}", fields["exitcode"]):
                raise ProxmoxBackendError("probe supervisor returned an invalid exit code")
            parsed["exitcode"] = int(fields["exitcode"])
        for encoded, target in (("stdout_b64", "stdout"), ("stderr_b64", "stderr")):
            value = fields.get(encoded, "")
            if len(value) > 24_000 or (value and not re.fullmatch(r"[A-Za-z0-9+/]*={0,2}", value)):
                raise ProxmoxBackendError("probe supervisor output exceeds the bounded format")
            try:
                parsed[target] = base64.b64decode(value, validate=True).decode("utf-8", errors="replace") if value else ""
            except (ValueError, base64.binascii.Error):
                raise ProxmoxBackendError("probe supervisor output is not valid base64") from None
        if state in _PROBE_TERMINAL_STATES and not parsed["resource_absent"]:
            raise ProxmoxBackendError("probe supervisor reported terminal state before resource disappearance")
        return parsed

    def _call_probe_supervisor(self, scenario_id: str, *, vmid: int, host_id: str,
                               operation_id: str, service_id: str, target_name: str,
                               action: str, timeout: int, payload: str | None = None,
                               require_isolation: bool) -> dict[str, Any]:
        service_id = _safe_id(service_id, "service id")
        if target_name != f"{_project_name(scenario_id)}-{service_id}":
            raise ProxmoxBackendError("probe supervisor target does not match its service identity")
        self._assert_owned(vmid, scenario_id, host_id)
        if require_isolation:
            isolation = self.isolation_report(scenario_id, vmid=vmid, host_id=host_id)
            if not isolation.get("checked") or not isolation.get("isolated"):
                raise ProxmoxBackendError("probe start requires verified worker isolation")
        encoded = base64.b64encode(payload.encode("utf-8")).decode("ascii") if payload is not None else ""
        command = ["/bin/sh", PROBE_SUPERVISOR_PATH, action, operation_id,
                   scenario_id, target_name, str(timeout), encoded]
        raw = self._guest_exec(vmid, command, scenario_id=scenario_id,
                               host_id=host_id, timeout=30)
        parsed = self._parse_supervisor_result(raw)
        parsed["qga_exitcode"] = raw.get("exitcode", 1)
        if raw.get("exitcode") not in {0, None} and parsed["state"] != "uncertain":
            raise ProxmoxBackendError("probe supervisor command failed before confirming operation state")
        return parsed

    def _install_probe_supervisor(self, vmid: int, scenario_id: str, host_id: str) -> None:
        self._guest_write(vmid, PROBE_SUPERVISOR_PATH, PROBE_SUPERVISOR_SCRIPT,
                          scenario_id, host_id)
        permissions = self._guest_exec(
            vmid, ["/usr/bin/chmod", "0700", PROBE_SUPERVISOR_PATH],
            scenario_id=scenario_id, host_id=host_id, timeout=20)
        if int(permissions.get("exitcode", 1)) != 0:
            raise ProxmoxBackendError("could not restrict permissions on the probe supervisor")

    @staticmethod
    def _probe_job_id(job_id: str) -> str:
        if not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9]{32}", job_id):
            raise ProxmoxBackendError("probe job id must be 32 lowercase hexadecimal characters")
        return job_id

    @staticmethod
    def _probe_generation_id(generation_id: str) -> str:
        if not isinstance(generation_id, str) or not re.fullmatch(r"[a-f0-9]{32}", generation_id):
            raise ProxmoxBackendError("worker generation id must be 32 lowercase hexadecimal characters")
        return generation_id

    def reserve_probe_operation(self, scenario_id: str, *, vmid: int, host_id: str,
                                generation_id: str, operation_id: str,
                                service_id: str, job_id: str) -> dict[str, Any]:
        """Persist a generation-bound launch fence before the POC job can start a probe."""
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        service_id = _safe_id(service_id, "service id")
        operation_id = self._probe_operation_id(operation_id)
        job_id = self._probe_job_id(job_id)
        generation_id = self._probe_generation_id(generation_id)
        if self.settings.mode != "live":
            return {"state": "blocked", "error": "live Proxmox mode is required to reserve a probe operation"}
        target_name = f"{_project_name(scenario_id)}-{service_id}"
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            held = _reservation(reservation_db, vmid)
            if (held is None or held["scenario_id"] != scenario_id or held["host_id"] != host_id
                    or held["vmid"] != vmid or held["state"] != "active"
                    or held.get("generation_id") != generation_id):
                raise ProxmoxBackendError("probe reservation requires its matching active worker")
            generation_id = self._probe_generation_id(held.get("generation_id"))
            existing = _probe_operation(reservation_db, operation_id)
            if existing:
                if (existing["scenario_id"], existing["host_id"], existing["vmid"],
                        existing["service_id"], existing["target_name"], existing["job_id"],
                        existing["generation_id"]) != (
                        scenario_id, host_id, vmid, service_id, target_name, job_id, generation_id):
                    raise ProxmoxBackendError("probe operation id is already bound to another job or worker generation")
                return {"state": existing["state"], "operation_id": operation_id,
                        "vmid": vmid, "host_id": host_id, "generation_id": generation_id,
                        "resource_absent": existing["state"] in _PROBE_TERMINAL_STATES}
            active_probe = _active_probe_for_worker(reservation_db, vmid)
            if active_probe:
                raise ProxmoxBackendError(
                    f"worker is already fenced by probe operation {active_probe['operation_id']}"
                )
            _create_probe_operation(
                reservation_db, operation_id=operation_id, scenario_id=scenario_id,
                host_id=host_id, vmid=vmid, service_id=service_id, target_name=target_name,
                generation_id=generation_id, job_id=job_id, state="reserved")
            return {"state": "reserved", "operation_id": operation_id, "vmid": vmid,
                    "host_id": host_id, "generation_id": generation_id,
                    "resource_absent": True}

    def active_probe_operations(self, scenario_id: str) -> list[dict[str, Any]]:
        """Read durable active fences, including reservations not yet attached to a POC job."""
        scenario_id = _safe_id(scenario_id, "scenario id")
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            return _active_probe_operations_for_scenario(reservation_db, scenario_id)

    def probe_operation(self, operation_id: str) -> dict[str, Any] | None:
        operation_id = self._probe_operation_id(operation_id)
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            return _probe_operation(reservation_db, operation_id)

    def start_probe_operation(self, scenario_id: str, *, vmid: int, host_id: str,
                              generation_id: str, job_id: str, operation_id: str,
                              service_id: str, script: str,
                              timeout: int) -> dict[str, Any]:
        """Start only an operation already reserved for this exact worker generation."""
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        service_id = _safe_id(service_id, "service id")
        generation_id = self._probe_generation_id(generation_id)
        job_id = self._probe_job_id(job_id)
        operation_id = self._probe_operation_id(operation_id)
        if not isinstance(script, str) or not script or "\x00" in script or len(script.encode("utf-8")) > 20_000:
            raise ProxmoxBackendError("probe script is empty or exceeds the strict bound")
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 300:
            raise ProxmoxBackendError("probe timeout exceeds the approved bound")
        if self.settings.mode != "live":
            return {"state": "blocked", "resource_absent": True,
                    "error": "live Proxmox mode is required to start a probe operation"}
        wrapped_script = ("import signal,sys" + chr(10)
                          + "signal.signal(signal.SIGALRM, lambda *_: sys.exit(124))" + chr(10)
                          + "signal.alarm(" + str(timeout) + ")" + chr(10)
                          + "exec(compile(" + repr(script) + ", '<cr-poc>', 'exec'))")
        target_name = f"{_project_name(scenario_id)}-{service_id}"
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            held = _reservation(reservation_db, vmid)
            if (held is None or held["scenario_id"] != scenario_id or held["host_id"] != host_id
                    or held["state"] != "active" or held.get("generation_id") != generation_id):
                raise ProxmoxBackendError("probe start requires its matching active worker reservation")
            existing = _probe_operation(reservation_db, operation_id)
            if (existing is None or (existing["scenario_id"], existing["host_id"], existing["vmid"],
                                     existing["service_id"], existing["target_name"], existing["job_id"],
                                     existing["generation_id"]) != (
                    scenario_id, host_id, vmid, service_id, target_name, job_id, generation_id)):
                raise ProxmoxBackendError("probe start requires its exact durable job and worker-generation fence")
            if existing["state"] != "reserved":
                if existing["state"] in _PROBE_TERMINAL_STATES:
                    return {"state": existing["state"], "resource_absent": True,
                            "exitcode": existing["exitcode"], "stdout": "", "stderr": ""}
                return {"state": existing["state"], "resource_absent": False}
            active_probe = _active_probe_for_worker(reservation_db, vmid)
            if active_probe and active_probe["operation_id"] != operation_id:
                raise ProxmoxBackendError("worker is fenced by a different probe operation")
            isolation = self.isolation_report(scenario_id, vmid=vmid, host_id=host_id)
            if not isolation.get("checked") or not isolation.get("isolated"):
                raise ProxmoxBackendError("probe start requires verified worker isolation")
            self._install_probe_supervisor(vmid, scenario_id, host_id)
            _update_probe_operation(reservation_db, operation_id, state="starting")
            try:
                result = self._call_probe_supervisor(
                    scenario_id, vmid=vmid, host_id=host_id, operation_id=operation_id,
                    service_id=service_id, target_name=target_name, action="start",
                    timeout=timeout, payload=wrapped_script, require_isolation=True)
            except Exception as exc:
                _update_probe_operation(reservation_db, operation_id, state="uncertain")
                return {"state": "uncertain", "resource_absent": False,
                        "error": f"probe launch outcome is uncertain ({type(exc).__name__})"}
            state = result["state"]
            _update_probe_operation(
                reservation_db, operation_id,
                state="running" if state == "running" else state,
                exitcode=result.get("exitcode"), stdout_b64=base64.b64encode(
                    result.get("stdout", "").encode("utf-8")).decode("ascii"),
                stderr_b64=base64.b64encode(result.get("stderr", "").encode("utf-8")).decode("ascii"),
            )
            return result

    def wait_probe_operation(self, scenario_id: str, *, operation_id: str,
                             vmid: int, host_id: str, generation_id: str,
                             timeout: int = 30) -> dict[str, Any]:
        """Read and persist one supervisor state without holding the placement lock while waiting."""
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        generation_id = self._probe_generation_id(generation_id)
        operation_id = self._probe_operation_id(operation_id)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 300:
            raise ProxmoxBackendError("probe wait timeout exceeds the approved bound")
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            held = _reservation(reservation_db, vmid)
            operation = _probe_operation(reservation_db, operation_id)
            if (held is None or held["scenario_id"] != scenario_id or held["host_id"] != host_id
                    or held["state"] != "active" or held.get("generation_id") != generation_id
                    or operation is None
                    or (operation["scenario_id"], operation["host_id"], operation["vmid"]) != (
                        scenario_id, host_id, vmid)
                    or operation.get("generation_id") != generation_id):
                raise ProxmoxBackendError("probe wait requires its matching active operation and reservation")
            if operation["state"] in _PROBE_TERMINAL_STATES:
                return {"state": operation["state"], "resource_absent": True,
                        "exitcode": operation["exitcode"],
                        "stdout": base64.b64decode(operation["stdout_b64"] or "").decode("utf-8", "replace"),
                        "stderr": base64.b64decode(operation["stderr_b64"] or "").decode("utf-8", "replace")}
            try:
                result = self._call_probe_supervisor(
                    scenario_id, vmid=vmid, host_id=host_id, operation_id=operation_id,
                    service_id=operation["service_id"], target_name=operation["target_name"],
                    action="wait", timeout=timeout, require_isolation=False)
            except Exception as exc:
                _update_probe_operation(reservation_db, operation_id, state="uncertain")
                return {"state": "uncertain", "resource_absent": False,
                        "error": f"probe wait outcome is uncertain ({type(exc).__name__})"}
            state = result["state"]
            _update_probe_operation(
                reservation_db, operation_id,
                state="running" if state == "running" else state,
                exitcode=result.get("exitcode"),
                stdout_b64=base64.b64encode(result.get("stdout", "").encode("utf-8")).decode("ascii"),
                stderr_b64=base64.b64encode(result.get("stderr", "").encode("utf-8")).decode("ascii"),
            )
            return result

    def cancel_probe_operation(self, scenario_id: str, *, operation_id: str,
                               vmid: int, host_id: str, generation_id: str,
                               service_id: str, job_id: str | None = None) -> dict[str, Any]:
        """Persist a cancel fence before asking the guest to stop and prove absence."""
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        service_id = _safe_id(service_id, "service id")
        generation_id = self._probe_generation_id(generation_id)
        if job_id is not None:
            job_id = self._probe_job_id(job_id)
        operation_id = self._probe_operation_id(operation_id)
        target_name = f"{_project_name(scenario_id)}-{service_id}"
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            operation = _probe_operation(reservation_db, operation_id)
            expected = (scenario_id, host_id, vmid, service_id, target_name, generation_id)
            if operation and (operation["scenario_id"], operation["host_id"], operation["vmid"],
                              operation["service_id"], operation["target_name"],
                              operation.get("generation_id")) == expected:
                if job_id is not None and operation.get("job_id") is None:
                    operation = _bind_legacy_probe_job(
                        reservation_db, operation_id=operation_id, scenario_id=scenario_id,
                        host_id=host_id, vmid=vmid, service_id=service_id,
                        target_name=target_name, generation_id=generation_id, job_id=job_id)
                elif job_id is not None and operation.get("job_id") != job_id:
                    raise ProxmoxBackendError("probe cancellation job identity does not match its durable operation")
                if operation["state"] in _PROBE_TERMINAL_STATES:
                    return {"state": operation["state"], "resource_absent": True,
                            "exitcode": operation["exitcode"],
                            "stdout": base64.b64decode(operation["stdout_b64"] or "").decode("utf-8", "replace"),
                            "stderr": base64.b64decode(operation["stderr_b64"] or "").decode("utf-8", "replace")}
            held = _reservation(reservation_db, vmid)
            if (held is None or held["scenario_id"] != scenario_id or held["host_id"] != host_id
                    or held["state"] != "active" or held.get("generation_id") != generation_id):
                raise ProxmoxBackendError("probe cancellation requires its matching active worker reservation")
            if operation is None:
                _create_probe_operation(reservation_db, operation_id=operation_id,
                                        scenario_id=scenario_id, host_id=host_id, vmid=vmid,
                                        service_id=service_id, target_name=target_name,
                                        generation_id=generation_id, job_id=job_id,
                                        state="cancel_requested")
                operation = _probe_operation(reservation_db, operation_id)
            elif (operation["scenario_id"], operation["host_id"], operation["vmid"],
                  operation["service_id"], operation["target_name"], operation["generation_id"]) != (
                    scenario_id, host_id, vmid, service_id, target_name, generation_id):
                raise ProxmoxBackendError("probe cancellation identity does not match its durable operation")
            if job_id is not None and operation.get("job_id") != job_id:
                raise ProxmoxBackendError("probe cancellation job identity does not match its durable operation")
            _update_probe_operation(reservation_db, operation_id, state="cancel_requested")
            try:
                self._install_probe_supervisor(vmid, scenario_id, host_id)
                result = self._call_probe_supervisor(
                    scenario_id, vmid=vmid, host_id=host_id, operation_id=operation_id,
                    service_id=service_id, target_name=target_name, action="cancel",
                    timeout=30, require_isolation=False)
            except Exception as exc:
                _update_probe_operation(reservation_db, operation_id, state="uncertain")
                return {"state": "uncertain", "resource_absent": False,
                        "error": f"probe cancellation is unconfirmed ({type(exc).__name__})"}
            state = result["state"]
            _update_probe_operation(
                reservation_db, operation_id, state=state,
                exitcode=result.get("exitcode"),
                stdout_b64=base64.b64encode(result.get("stdout", "").encode("utf-8")).decode("ascii"),
                stderr_b64=base64.b64encode(result.get("stderr", "").encode("utf-8")).decode("ascii"),
            )
            return result

    def join_probe_operation(self, scenario_id: str, *, operation_id: str,
                             vmid: int, host_id: str, generation_id: str,
                             service_id: str,
                             timeout: int = 30) -> dict[str, Any]:
        """Poll until the helper is terminal and absent, or mark the operation uncertain."""
        scenario_id, host_id = _safe_id(scenario_id, "scenario id"), _safe_id(host_id, "host id")
        service_id = _safe_id(service_id, "service id")
        generation_id = self._probe_generation_id(generation_id)
        operation_id = self._probe_operation_id(operation_id)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 300:
            raise ProxmoxBackendError("probe join timeout exceeds the approved bound")
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            operation = _probe_operation(reservation_db, operation_id)
            if (operation is None or (operation["scenario_id"], operation["host_id"],
                                      operation["vmid"], operation["service_id"],
                                      operation.get("generation_id")) != (
                    scenario_id, host_id, vmid, service_id, generation_id)):
                raise ProxmoxBackendError("probe join identity does not match its durable operation")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self.wait_probe_operation(scenario_id, operation_id=operation_id,
                                               vmid=vmid, host_id=host_id,
                                               generation_id=generation_id,
                                               timeout=min(30, max(1, int(deadline - time.monotonic()))))
            if result.get("state") in _PROBE_TERMINAL_STATES and result.get("resource_absent") is True:
                return result
            if result.get("state") == "uncertain":
                return result
            time.sleep(min(self.settings.task_poll_interval, max(0, deadline - time.monotonic())))
        with _placement_lock(self.settings.reservation_db) as reservation_db:
            operation = _probe_operation(reservation_db, operation_id)
            if operation and (operation["scenario_id"], operation["host_id"], operation["vmid"]) == (
                    scenario_id, host_id, vmid) and operation.get("generation_id") == generation_id \
                    and operation["state"] not in _PROBE_TERMINAL_STATES:
                _update_probe_operation(reservation_db, operation_id, state="uncertain")
        return {"state": "uncertain", "resource_absent": False,
                "error": "probe helper did not reach a confirmed terminal state before join timeout"}

    def _guest_exec(self, vmid: int, command: list[str], *, scenario_id: str,
                    host_id: str, timeout: int = 60) -> dict[str, Any]:
        if not 900100 <= vmid <= 900999 or vmid in PROTECTED_VMIDS:
            raise ProxmoxBackendError("guest command VMID is outside the worker range")
        if not command or any(not isinstance(arg, str) or "\x00" in arg for arg in command):
            raise ProxmoxBackendError("invalid guest command")
        if timeout < 1 or timeout > 900:
            raise ProxmoxBackendError("guest command timeout exceeds bound")
        self._assert_owned(vmid, scenario_id, host_id)
        response = _data(self.client.request_owned("POST", f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/agent/exec",
                                                   scenario_id=scenario_id, host_id=host_id,
                                                   backend_instance=_BACKEND_INSTANCE,
                                                   data={"command": command},
                                                   purpose="execute inside owned guest via QGA"))
        pid = int(response.get("pid", 0))
        if pid <= 0:
            return dict(response) if isinstance(response, Mapping) else {"result": response}
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = _data(self.client.request("GET", f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/agent/exec-status", params={"pid": pid}, purpose="poll QGA process"))
            if result.get("exited"):
                stdout = str(result.get("out-data", "") or "")[:65536]
                stderr = str(result.get("err-data", "") or "")[:16384]
                return {"exitcode": result.get("exitcode", 1), "stdout": redact_output(stdout), "stderr": redact_output(stderr, 16384)}
            time.sleep(min(self.settings.task_poll_interval, max(0, deadline - time.monotonic())))
        raise ProxmoxBackendError("guest process exceeded timeout")

    def _guest_write(self, vmid: int, path: str, content: str, scenario_id: str, host_id: str) -> None:
        allowed_paths = {"/opt/cr-runtime/docker-compose.yml", _COMPOSE_ENV_GUEST,
                         f"{_DEMO_APP_GUEST}/Dockerfile", f"{_DEMO_APP_GUEST}/server.py",
                         PROBE_SUPERVISOR_PATH}
        if getattr(self.client, "access", None) is not None:
            allowed_paths |= pve_access.TRAINING_GUEST_FILES
        if path not in allowed_paths or len(content.encode()) > 60_000:
            raise ProxmoxBackendError("guest file path or size is not allowed")
        self._assert_owned(vmid, scenario_id, host_id)
        self._guest_exec(vmid, ["/usr/bin/install", "-d", "-m", "0700", "/opt/cr-runtime",
                                _DEMO_APP_GUEST, *(["/opt/cr-runtime/access"]
                                                   if path in pve_access.TRAINING_GUEST_FILES else [])],
                         scenario_id=scenario_id, host_id=host_id, timeout=20)
        self.client.request_owned("POST", f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/agent/file-write",
                                  scenario_id=scenario_id, host_id=host_id, backend_instance=_BACKEND_INSTANCE,
                                  data={"file": path, "content": content},
                                  purpose="write compose file inside owned guest via QGA")

    def _compose_ps(self, vmid: int, scenario_id: str, host_id: str) -> dict[str, Any]:
        return self._guest_exec(vmid, _compose_command(scenario_id, "ps", "--format", "json"),
                                scenario_id=scenario_id, host_id=host_id, timeout=60)

    def _wait_stopped(self, vmid: int) -> None:
        deadline = time.monotonic() + min(self.settings.task_timeout, 180)
        while time.monotonic() < deadline:
            status = self._get(f"/api2/json/nodes/pve4-bbf/qemu/{vmid}/status/current")
            if status.get("status") == "stopped":
                return
            time.sleep(self.settings.task_poll_interval)
        raise ProxmoxBackendError(f"worker {vmid} was not verified stopped within the shutdown bound; "
                                  "it was not deleted and the reservation is retained")


def _pool_vmids(members: Any) -> set[int]:
    result: set[int] = set()
    if not isinstance(members, list):
        return result
    for member in members:
        value = member.get("vmid") if isinstance(member, Mapping) else member
        try:
            result.add(int(value))
        except (TypeError, ValueError):
            continue
    return result


def _disk_size_gib(volume_config: str) -> int | None:
    match = re.search(r"(?:^|,)size=(\d+(?:\.\d+)?)([KMGTP])(?:i?B)?(?:,|$)", volume_config, re.IGNORECASE)
    if not match:
        return None
    size = float(match.group(1))
    unit = match.group(2).upper()
    scale = {"K": 1 / 1024**2, "M": 1 / 1024, "G": 1, "T": 1024, "P": 1024**2}[unit]
    gib = size * scale
    if not gib.is_integer():
        return None
    return int(gib)


def _description(value: Any) -> dict[str, Any]:
    if not isinstance(value, str) or len(value) > 4096:
        return {}
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}
