"""Per-student lab provisioning (student-platform Phase 4).

Each logged-in student gets their OWN training-mode worker for their assigned scenario. This module
adds the per-student layer ON TOP of the reviewed Proxmox backend; it never reimplements placement,
isolation, the access layer or teardown:

  * VMID (900100-900999) and access IP come from ``ProxmoxBackend.up(deploy_mode="training")``: the
    reservation DB (``pve_worker_reservations``, PK vmid, UNIQUE(scenario_id, host_id)) and the
    farm-global access-IP registry (``CR_PVE_ACCESS_REGISTRY``) under the backend's placement lock.
  * Each student's lab uses its own backend ``host_id`` (``lab-s<student_id>``), so N students on the
    same scenario hold N distinct reservations, and the same student can never hold two.
  * Teardown is ``ProxmoxBackend.down`` (verified, revokes the bastion key first), with
    ``recover_down`` as the fallback; the periodic sweep also runs the owner-token ``reap_orphans``.

This module's own state (``labs.db``, table ``student_labs``) records per-student ownership
(student, scenario, vmid, access IP, bastion port, reservation generation, lab nonce) and lifecycle:

    queued -> provisioning -> ready -> stopping -> stopped
                     \\-> error            \\-> teardown_failed (cleanup retried by the sweep)

A partial UNIQUE index allows at most one live lab per student (idempotent start). Live labs that
hold a worker count against ``CR_MAX_CONCURRENT_LABS``; beyond it a start is queued (FIFO) or, with
``CR_LAB_QUEUE=false``, rejected.

Backend calls are serialized in this process (``_BACKEND_LOCK``): the backend holds an EXCLUSIVE
SQLite transaction for a whole deployment (minutes) and a second caller would otherwise fail on the
60 s busy timeout. Students are still admitted in parallel; workers are built one after another.

The student's private key is kept only in this process's memory (never written to disk or the
audit DB), handed out only to the owning student, and dropped at teardown. After an API restart a
running lab has no downloadable key; the student stops it and starts a new one.
"""
from __future__ import annotations

import hashlib
import ipaddress
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from typing import Any, Callable

import yaml

from app import config, store, store_auth

log = logging.getLogger(__name__)

_DB = config.DATA_DIR / "labs.db"
_LOCK = threading.RLock()            # this module's SQLite writes
_BACKEND_LOCK = threading.Lock()     # one backend operation at a time (see module docstring)
_SWEEP_LOCK = threading.Lock()
_BOOT = secrets.token_hex(8)         # rows touched by an earlier API process are recovered by the sweep
_KEYS: dict[str, str] = {}           # lab_id -> private key (memory only)
_FUTURES: set[Future] = set()
_FUTURES_LOCK = threading.Lock()
_EXECUTOR: ThreadPoolExecutor | None = None

LIVE_STATES = ("queued", "provisioning", "ready", "stopping", "teardown_failed")
HOLDING_STATES = ("provisioning", "ready", "stopping", "teardown_failed")   # count against capacity
ALL_STATES = LIVE_STATES + ("stopped", "error")
BASTION_USER = "cr"
_MAX_CLEANUP_ATTEMPTS = 5
_HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}))*$")


class _StoppedEarly(Exception):
    pass


class LabError(Exception):
    """A start/stop request that cannot be served. ``code`` is stable and shown to the UI."""

    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


# ----------------------------------------------------------------------------- settings

def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(low, min(high, value))


def max_concurrent_labs() -> int:
    from app.deploy.backends.proxmox import MAX_WORKER_VMS
    return _int_env("CR_MAX_CONCURRENT_LABS", 3, 1, MAX_WORKER_VMS)


def lab_ttl_seconds() -> int:
    return _int_env("CR_LAB_TTL_SECONDS", 2 * 3600, 300, 24 * 3600)


def queue_enabled() -> bool:
    return os.getenv("CR_LAB_QUEUE", "true").strip().lower() != "false"


def sweep_seconds() -> int:
    return _int_env("CR_LAB_SWEEP_SECONDS", 60, 5, 3600)


def reaper_apply() -> bool:
    return os.getenv("CR_LAB_REAPER_APPLY", "true").strip().lower() != "false"


def bastion_endpoint() -> tuple[str | None, int]:
    host = os.getenv("CR_PVE_ACCESS_BASTION_HOST", "").strip()
    port = _int_env("CR_PVE_ACCESS_BASTION_PORT", 22, 1, 65535)
    if host:
        try:
            host = str(ipaddress.ip_address(host))
        except ValueError:
            host = host if _HOST_RE.fullmatch(host) else ""
    return (host or None), port


# Injectable for tests: a callable returning an object with the ProxmoxBackend lifecycle methods.
_backend_factory: Callable[[], Any] | None = None


def set_backend_factory(factory: Callable[[], Any] | None) -> None:
    global _backend_factory
    _backend_factory = factory


def _backend() -> Any:
    if _backend_factory is not None:
        return _backend_factory()
    from app.deploy import manager
    return manager._proxmox_backend()


def service_problems() -> list[str]:
    """Why the lab service cannot provision right now (empty = available). Fail closed."""
    problems: list[str] = []
    if _backend_factory is None:
        if os.getenv("CR_DEPLOY_BACKEND", "local-docker").strip().lower() != "proxmox":
            problems.append("CR_DEPLOY_BACKEND is not 'proxmox'")
        if os.getenv("CR_PVE_MODE", "probe").strip().lower() != "live":
            problems.append("CR_PVE_MODE is not 'live'")
        if os.getenv("CR_PVE_TRAINING_ENABLED", "").strip().lower() != "true":
            problems.append("CR_PVE_TRAINING_ENABLED is not 'true'")
    if bastion_endpoint()[0] is None:
        problems.append("CR_PVE_ACCESS_BASTION_HOST is not set to a valid host name or address")
    return problems


# ----------------------------------------------------------------------------- storage

def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(_DB, timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=30000")
    states = ",".join(f"'{s}'" for s in ALL_STATES)
    live = ",".join(f"'{s}'" for s in LIVE_STATES)
    c.execute(
        f"""CREATE TABLE IF NOT EXISTS student_labs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, lab_id TEXT UNIQUE NOT NULL, student_id INTEGER NOT NULL,
            scenario_id TEXT NOT NULL, host_id TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ({states})),
            stop_requested INTEGER NOT NULL DEFAULT 0, stop_reason TEXT,
            vmid INTEGER, access_ip TEXT, ssh_port INTEGER, bastion_host TEXT, bastion_port INTEGER,
            generation_id TEXT, key_fingerprint TEXT, key_expires_at TEXT,
            error_code TEXT, error TEXT, cleanup_attempts INTEGER NOT NULL DEFAULT 0, boot TEXT,
            created_at REAL, started_at REAL, ready_at REAL, expires_at REAL, ended_at REAL, updated_at REAL
        )""")
    # Hard guarantees even if application logic were wrong: one live lab per student, and no two
    # live labs on the same VMID or access IP.
    c.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS student_labs_one_live ON student_labs(student_id) "
              f"WHERE state IN ({live})")
    c.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS student_labs_live_vmid ON student_labs(vmid) "
              f"WHERE vmid IS NOT NULL AND state IN ({live})")
    c.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS student_labs_live_ip ON student_labs(access_ip) "
              f"WHERE access_ip IS NOT NULL AND state IN ({live})")
    return c


class _Txn:
    """BEGIN IMMEDIATE transaction under the module lock (serializes writers across threads/processes)."""

    def __enter__(self) -> sqlite3.Connection:
        _LOCK.acquire()
        try:
            self.c = _conn()
            self.c.execute("BEGIN IMMEDIATE")
        except Exception:
            _LOCK.release()
            raise
        return self.c

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self.c.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.c.close()
            _LOCK.release()


def _row(lab_id: str) -> dict[str, Any] | None:
    with _Txn() as c:
        row = c.execute("SELECT * FROM student_labs WHERE lab_id=?", (lab_id,)).fetchone()
    return dict(row) if row else None


def _update(lab_id: str, **fields: Any) -> None:
    fields["updated_at"] = time.time()
    cols = ", ".join(f"{k}=?" for k in fields)
    with _Txn() as c:
        c.execute(f"UPDATE student_labs SET {cols} WHERE lab_id=?", (*fields.values(), lab_id))


def _live_row(c: sqlite3.Connection, student_id: int) -> dict[str, Any] | None:
    live = ",".join("?" * len(LIVE_STATES))
    row = c.execute(f"SELECT * FROM student_labs WHERE student_id=? AND state IN ({live})",
                    (student_id, *LIVE_STATES)).fetchone()
    return dict(row) if row else None


def _holding_count(c: sqlite3.Connection) -> int:
    held = ",".join("?" * len(HOLDING_STATES))
    return int(c.execute(f"SELECT COUNT(*) FROM student_labs WHERE state IN ({held})", HOLDING_STATES).fetchone()[0])


def _queue_position(c: sqlite3.Connection, row: dict[str, Any]) -> int | None:
    if row["state"] != "queued":
        return None
    return int(c.execute("SELECT COUNT(*) FROM student_labs WHERE state='queued' AND id<=?", (row["id"],)).fetchone()[0])


def host_id_for(student_id: int) -> str:
    return f"lab-s{int(student_id)}"


# ----------------------------------------------------------------------------- background work

def _executor() -> ThreadPoolExecutor:
    global _EXECUTOR
    if _EXECUTOR is None:
        _EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="cr-lab")
    return _EXECUTOR


def _dispatch(fn: Callable[..., Any], *args: Any) -> None:
    def run() -> None:
        try:
            fn(*args)
        except Exception:   # never let a worker thread die silently
            log.exception("lab background task %s failed", getattr(fn, "__name__", fn))

    future = _executor().submit(run)
    with _FUTURES_LOCK:
        _FUTURES.add(future)
    future.add_done_callback(lambda f: _discard(f))


def _discard(future: Future) -> None:
    with _FUTURES_LOCK:
        _FUTURES.discard(future)


def wait_idle(timeout: float = 30) -> bool:
    """Wait until no provisioning/teardown task is running (tests, shutdown). True when idle."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with _FUTURES_LOCK:
            pending = list(_FUTURES)
        if not pending:
            return True
        for future in pending:
            try:
                future.result(timeout=max(0.01, deadline - time.monotonic()))
            except Exception:
                pass
    with _FUTURES_LOCK:
        return not _FUTURES


# ----------------------------------------------------------------------------- scenario helpers

def _assigned_scenario(student_id: int, scenario_id: str | None) -> str:
    assigned = [a["scenario_id"] for a in store_auth.list_assignments(student_id)]
    if not assigned:
        raise LabError("no_assignment", "no lab is assigned to this student", 409)
    if scenario_id is None:
        return assigned[-1]          # the most recent assignment
    if scenario_id not in assigned:
        raise LabError("not_assigned", "this scenario is not assigned to this student", 403)
    return scenario_id


def _compose_for(scenario_id: str) -> str:
    from app.iac.generator import (PlanError, get_generated, inventory_confirmation_message,
                                   inventory_plan_blockers)
    try:
        blockers = inventory_plan_blockers(store.get(scenario_id))
        if blockers:
            raise LabError("not_ready", inventory_confirmation_message(blockers), 409)
        return get_generated(scenario_id)["compose"]
    except (FileNotFoundError, PlanError, KeyError) as exc:
        raise LabError("not_ready", f"the lab environment is not prepared yet ({type(exc).__name__})", 409) from None


def _target_hint(scenario_id: str) -> dict[str, Any]:
    """Services the jump box can reach (they share a network with the attacker service)."""
    hint: dict[str, Any] = {"scenario_name": None, "targets": []}
    try:
        ir = store.get(scenario_id)
        hint["scenario_name"] = (ir or {}).get("name") if isinstance(ir, dict) else None
    except Exception:
        pass
    try:
        from app.deploy.backends.pve_access import AccessSettings
        from app.iac.generator import get_generated
        services = (yaml.safe_load(get_generated(scenario_id)["compose"]) or {}).get("services") or {}
        attacker_name = AccessSettings.from_env().attacker_service

        def nets(svc: Any) -> set[str]:
            value = svc.get("networks") if isinstance(svc, dict) else None
            return set(value if isinstance(value, list) else (value or {}))

        vantage = nets(services.get(attacker_name))
        hint["targets"] = sorted(name for name, svc in services.items()
                                 if name != attacker_name and nets(svc) & vantage)
    except Exception:
        pass
    return hint


# ----------------------------------------------------------------------------- public API

def start_lab(student_id: int, scenario_id: str | None = None) -> dict[str, Any]:
    """Provision the student's assigned lab. Idempotent: an existing live lab is returned as is."""
    with _Txn() as c:
        existing = _live_row(c, student_id)
    if existing:
        return lab_view(student_id)
    problems = service_problems()
    if problems:
        log.warning("lab service unavailable: %s", "; ".join(problems))
        raise LabError("service_unavailable", "the lab service is not available", 503)
    scenario_id = _assigned_scenario(student_id, scenario_id)
    _compose_for(scenario_id)                       # fail fast when the environment is not prepared
    now = time.time()
    lab_id = secrets.token_hex(8)
    bastion_host, bastion_port = bastion_endpoint()
    try:
        with _Txn() as c:
            if _live_row(c, student_id):
                state = None                        # lost the race to a concurrent start: return that lab
            else:
                if _holding_count(c) < max_concurrent_labs():
                    state = "provisioning"
                elif queue_enabled():
                    state = "queued"
                else:
                    raise LabError("capacity_full", "all lab slots are in use; try again later", 429)
                c.execute("INSERT INTO student_labs(lab_id, student_id, scenario_id, host_id, state, bastion_host, "
                          "bastion_port, boot, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                          (lab_id, student_id, scenario_id, host_id_for(student_id), state, bastion_host,
                           bastion_port, _BOOT, now, now))
    except sqlite3.IntegrityError:
        state = None                                # the partial unique index caught a concurrent start
    if state == "provisioning":
        _dispatch(_provision, lab_id)
    return lab_view(student_id)


def stop_lab(student_id: int, reason: str = "student") -> dict[str, Any]:
    """Tear down the student's live lab (any state). Returns the resulting view."""
    _request_stop(student_id, reason)
    return lab_view(student_id)


def _request_stop(student_id: int, reason: str) -> None:
    dispatch = None
    with _Txn() as c:
        row = _live_row(c, student_id)
        if row is None:
            return
        lab_id, now = row["lab_id"], time.time()
        if row["state"] == "queued":
            c.execute("UPDATE student_labs SET state='stopped', stop_reason=?, ended_at=?, updated_at=? "
                      "WHERE lab_id=?", (reason, now, now, lab_id))
        elif row["state"] == "provisioning":
            # The backend call cannot be interrupted; _provision tears down as soon as it returns.
            c.execute("UPDATE student_labs SET stop_requested=1, stop_reason=COALESCE(stop_reason, ?), updated_at=? "
                      "WHERE lab_id=?", (reason, now, lab_id))
        elif row["state"] == "ready":
            c.execute("UPDATE student_labs SET state='stopping', stop_requested=1, stop_reason=?, boot=?, "
                      "updated_at=? WHERE lab_id=?", (reason, _BOOT, now, lab_id))
            dispatch = lab_id
    if dispatch:
        _KEYS.pop(dispatch, None)      # access ends for the student now, before the worker is gone
        _dispatch(_teardown, dispatch)


def lab_view(student_id: int) -> dict[str, Any]:
    """What the student sees. Never contains the private key (see private_key())."""
    with _Txn() as c:
        row = _live_row(c, student_id)
        if row is None:
            last = c.execute("SELECT * FROM student_labs WHERE student_id=? ORDER BY id DESC LIMIT 1",
                             (student_id,)).fetchone()
            row = dict(last) if last and last["state"] == "error" else None
        position = _queue_position(c, row) if row else None
    view: dict[str, Any] = {"state": "none", "service_available": not service_problems(),
                            "max_concurrent_labs": max_concurrent_labs(), "ttl_seconds": lab_ttl_seconds()}
    if row is None:
        return view
    state = row["state"]
    if state == "teardown_failed" or (state == "provisioning" and row["stop_requested"]):
        state = "stopping"
    view.update(state=state, lab_id=row["lab_id"], scenario_id=row["scenario_id"],
                created_at=row["created_at"], ready_at=row["ready_at"], expires_at=row["expires_at"],
                queue_position=position, stop_reason=row["stop_reason"],
                cleanup_pending=row["state"] == "teardown_failed")
    if state == "error":
        view["error_code"] = row["error_code"] or "provision_failed"
    if state == "ready":
        view["connection"] = connection_info(row)
        view["target_hint"] = _target_hint(row["scenario_id"])
    return view


def connection_info(row: dict[str, Any]) -> dict[str, Any]:
    vmid, ip, port = int(row["vmid"]), str(ipaddress.IPv4Address(row["access_ip"])), int(row["ssh_port"])
    bastion_host, bastion_port = row["bastion_host"], int(row["bastion_port"] or 22)
    from app.deploy.backends.pve_access import JUMP_USER
    key_file = f"cr-lab-{vmid}"
    jump = f"ssh -i {key_file} -o IdentitiesOnly=yes -p {bastion_port} -W %h:%p {BASTION_USER}@{bastion_host}"
    command = f'ssh -i {key_file} -o IdentitiesOnly=yes -o ProxyCommand="{jump}" -p {port} {JUMP_USER}@{ip}'
    ssh_config = (f"Host cr-bastion\n  HostName {bastion_host}\n  Port {bastion_port}\n  User {BASTION_USER}\n"
                  f"  IdentityFile ~/.ssh/{key_file}\n  IdentitiesOnly yes\n"
                  f"Host {key_file}\n  HostName {ip}\n  Port {port}\n  User {JUMP_USER}\n"
                  f"  IdentityFile ~/.ssh/{key_file}\n  IdentitiesOnly yes\n  ProxyJump cr-bastion\n")
    return {"gateway_host": bastion_host, "gateway_port": bastion_port, "gateway_user": BASTION_USER,
            "host": ip, "port": port, "username": JUMP_USER, "key_filename": key_file,
            "key_fingerprint": row["key_fingerprint"], "key_available": row["lab_id"] in _KEYS,
            "ssh_command": command, "ssh_config": ssh_config}


def private_key(student_id: int) -> tuple[str, str] | None:
    """(filename, OpenSSH private key) for the student's READY lab, or None."""
    with _Txn() as c:
        row = _live_row(c, student_id)
    if row is None or row["state"] != "ready":
        return None
    key = _KEYS.get(row["lab_id"])
    return (f"cr-lab-{int(row['vmid'])}", key) if key else None


def list_live() -> list[dict[str, Any]]:
    """Every live lab for the instructor view (no keys)."""
    live = ",".join("?" * len(LIVE_STATES))
    with _Txn() as c:
        rows = [dict(r) for r in c.execute(f"SELECT * FROM student_labs WHERE state IN ({live}) ORDER BY id",
                                           LIVE_STATES).fetchall()]
        positions = {r["lab_id"]: _queue_position(c, r) for r in rows}
    users = {u["id"]: u["username"] for u in store_auth.list_users("student")}
    return [{"lab_id": r["lab_id"], "student_id": r["student_id"], "username": users.get(r["student_id"]),
             "scenario_id": r["scenario_id"], "state": r["state"], "stop_requested": bool(r["stop_requested"]),
             "stop_reason": r["stop_reason"], "vmid": r["vmid"], "access_ip": r["access_ip"],
             "bastion_port": r["bastion_port"], "generation_id": r["generation_id"],
             "queue_position": positions[r["lab_id"]], "created_at": r["created_at"], "ready_at": r["ready_at"],
             "expires_at": r["expires_at"], "error": r["error"], "cleanup_attempts": r["cleanup_attempts"]}
            for r in rows]


def capacity() -> dict[str, Any]:
    with _Txn() as c:
        holding = _holding_count(c)
        queued = int(c.execute("SELECT COUNT(*) FROM student_labs WHERE state='queued'").fetchone()[0])
    return {"max_concurrent_labs": max_concurrent_labs(), "in_use": holding, "queued": queued,
            "queue_enabled": queue_enabled()}


# ----------------------------------------------------------------------------- provisioning / teardown

def _audit(scenario_id: str, action: str, state: str, details: dict[str, Any]) -> None:
    # "lab_up"/"lab_down" are not "up"/"down": they never change the scenario's analysis deployment state.
    try:
        from app.deploy import manager
        manager.record(scenario_id, action, state, details)
    except Exception:
        log.exception("could not write lab audit record")


def _error_code(outcome: dict[str, Any]) -> str:
    state = str(outcome.get("state") or "")
    if state in {"reservation_conflict", "preflight_failed"}:
        return "farm_busy"
    if outcome.get("isolation_failed"):
        return "isolation_failed"
    return "provision_failed"


def _provision(lab_id: str) -> None:
    row = _row(lab_id)
    if row is None or row["state"] != "provisioning":
        return
    _update(lab_id, boot=_BOOT, started_at=time.time())
    scenario_id, host_id = row["scenario_id"], row["host_id"]
    outcome: dict[str, Any]
    access: Any = None
    backend = None
    try:
        compose = _compose_for(scenario_id)
        digest = hashlib.sha256(compose.encode("utf-8")).hexdigest()
        with _BACKEND_LOCK:
            # Waiting for the lock can take minutes (other labs build first): re-check the stop request.
            if (_row(lab_id) or {}).get("stop_requested"):
                raise _StoppedEarly()
            backend = _backend()
            outcome = backend.up(scenario_id, compose, host_id=host_id, attach_lab_network=False,
                                 compose_sha256=digest, deploy_mode="training")
            if not isinstance(outcome, dict):
                outcome = {"ok": False, "state": "failed", "error": "backend returned invalid data"}
            access = outcome.pop("access", None)
            success = outcome.get("ok") is True and outcome.get("state") == "running" and isinstance(access, dict)
            if success:
                # Same independent re-check the manager does after an analysis deploy.
                from app.deploy import manager
                isolation = manager._proxmox_isolation_report(scenario_id, outcome.get("vmid"), host_id,
                                                              backend=backend)
                if not isolation.get("isolated"):
                    success = False
                    outcome.update(ok=False, state="failed", isolation_failed=True,
                                   error=isolation.get("error") or "lab isolation was not confirmed")
    except _StoppedEarly:
        _finish(lab_id, "stopped")              # stopped before anything was created
        _promote_queue()
        return
    except LabError as exc:
        _update(lab_id, state="error", error_code=exc.code, error=exc.message, ended_at=time.time())
        _audit(scenario_id, "lab_up", "failed", {"lab_id": lab_id, "student_id": row["student_id"],
                                                 "host_id": host_id, "error": exc.message})
        _promote_queue()
        return
    except Exception as exc:
        outcome, success = {"ok": False, "state": "failed", "error": f"lab deployment failed: {type(exc).__name__}"}, False

    vmid = outcome.get("vmid") if isinstance(outcome.get("vmid"), int) else None
    details = {"lab_id": lab_id, "student_id": row["student_id"], "host_id": host_id, "vmid": vmid,
               "generation_id": outcome.get("generation_id"), "deploy_mode": "training",
               "result": {k: v for k, v in outcome.items() if k not in {"containers", "plan"}}}
    if success:
        try:
            key_expiry = datetime.fromisoformat(str(access["expires_at"])).timestamp()
        except (KeyError, ValueError):
            key_expiry = None
        now = time.time()
        expires = now + lab_ttl_seconds()
        if key_expiry is not None:
            expires = min(expires, key_expiry)
        _KEYS[lab_id] = str(access["private_key"])
        try:
            _update(lab_id, state="ready", vmid=vmid, access_ip=str(access["access_ip"]),
                    ssh_port=int(access["ssh_port"]), generation_id=outcome.get("generation_id"),
                    key_fingerprint=access.get("key_fingerprint"), key_expires_at=access.get("expires_at"),
                    ready_at=now, expires_at=expires)
        except Exception as exc:
            # The worker runs but we could not record it: never hand it out; tear it down.
            _KEYS.pop(lab_id, None)
            _update(lab_id, state="stopping", vmid=vmid, stop_requested=1, stop_reason="record_failed",
                    error=f"could not record lab ownership ({type(exc).__name__})")
            _audit(scenario_id, "lab_up", "failed", {**details, "error": "ownership record failed"})
            _teardown(lab_id)
            return
        _audit(scenario_id, "lab_up", "running", {**details, "access_ip": access["access_ip"]})
        # A stop that arrived while the worker was being built is honoured now.
        with _Txn() as c:
            claimed = c.execute("UPDATE student_labs SET state='stopping', updated_at=? WHERE lab_id=? "
                                "AND state='ready' AND stop_requested=1", (time.time(), lab_id)).rowcount == 1
        if claimed:
            _KEYS.pop(lab_id, None)
            _teardown(lab_id)
        return

    # Failure: the backend cleans up after itself; prove nothing is left before releasing the slot.
    error = str(outcome.get("error") or outcome.get("state") or "lab deployment failed")
    _update(lab_id, error=error, error_code=_error_code(outcome))   # vmid stays in the audit record only
    cleanup = _cleanup(scenario_id, host_id, backend)
    details["cleanup"] = cleanup
    if cleanup.get("ok"):
        _finish(lab_id, "error")
    else:
        _update(lab_id, state="teardown_failed", cleanup_attempts=1)
    _audit(scenario_id, "lab_up", "failed", details)
    _promote_queue()


def _held_reservation(backend: Any, scenario_id: str, host_id: str) -> dict[str, Any] | None:
    """This lab's durable backend reservation, read under the backend's own placement lock."""
    from app.deploy.backends.proxmox import _placement_lock, _reservations
    with _placement_lock(backend.settings.reservation_db) as db:
        return next((dict(h) for h in _reservations(db)
                     if h["scenario_id"] == scenario_id and h["host_id"] == host_id), None)


def _cleanup(scenario_id: str, host_id: str, backend: Any = None) -> dict[str, Any]:
    """Verified teardown of whatever this lab still holds.

    Keyed on THIS lab's reservation (scenario_id, host_id), not on the scenario: other students may
    hold workers of the same scenario. No reservation means nothing of this lab is held; a worker
    without any reservation is an orphan that the owner-token reaper in sweep() removes.
    """
    with _BACKEND_LOCK:
        try:
            backend = backend or _backend()
            held = _held_reservation(backend, scenario_id, host_id)
        except Exception as exc:
            return {"ok": False, "error": f"backend unavailable: {type(exc).__name__}"}
        if held is None:
            return {"ok": True, "method": "none", "state": "no_reservation"}
        vmid = held["vmid"]
        try:
            result = backend.down(scenario_id, vmid=vmid, host_id=host_id)
            if isinstance(result, dict) and result.get("ok") is True:
                return {"ok": True, "method": "down", "vmid": vmid,
                        "access_revocation": result.get("access_revocation")}
            down_error = str((result or {}).get("error") or "down did not confirm removal")
        except Exception as exc:
            down_error = str(exc) or type(exc).__name__
        # down() refuses partial lifecycles (e.g. a clone interrupted by an API restart);
        # recover_down() proves and removes exactly those. Our host has a matching row here.
        try:
            recovery = backend.recover_down(scenario_id, host_id=host_id)
        except Exception as exc:
            return {"ok": False, "method": "recover_down", "vmid": vmid,
                    "error": f"{down_error}; recovery failed: {type(exc).__name__}"}
        ok = isinstance(recovery, dict) and recovery.get("ok") is True
        return {"ok": ok, "method": "recover_down", "vmid": vmid,
                **({} if ok else {"error": f"{down_error}; {(recovery or {}).get('error') or 'recovery unconfirmed'}"})}


def _finish(lab_id: str, state: str) -> None:
    _KEYS.pop(lab_id, None)
    _update(lab_id, state=state, ended_at=time.time())


_TEARDOWNS: set[str] = set()


def _teardown(lab_id: str) -> None:
    with _FUTURES_LOCK:
        if lab_id in _TEARDOWNS:
            return                      # already being torn down by another thread
        _TEARDOWNS.add(lab_id)
    try:
        _teardown_once(lab_id)
    finally:
        with _FUTURES_LOCK:
            _TEARDOWNS.discard(lab_id)


def _teardown_once(lab_id: str) -> None:
    row = _row(lab_id)
    if row is None or row["state"] not in {"stopping", "teardown_failed"}:
        return
    _KEYS.pop(lab_id, None)
    _update(lab_id, boot=_BOOT)
    cleanup = _cleanup(row["scenario_id"], row["host_id"])
    attempts = int(row["cleanup_attempts"] or 0) + 1
    if cleanup.get("ok"):
        _update(lab_id, cleanup_attempts=attempts)
        _finish(lab_id, "stopped")
    else:
        _update(lab_id, state="teardown_failed", cleanup_attempts=attempts,
                error=str(cleanup.get("error") or "teardown failed"))
    _audit(row["scenario_id"], "lab_down", "stopped" if cleanup.get("ok") else "failed",
           {"lab_id": lab_id, "student_id": row["student_id"], "host_id": row["host_id"], "vmid": row["vmid"],
            "reason": row["stop_reason"], "cleanup": cleanup})
    _promote_queue()


def _promote_queue() -> list[str]:
    """Move queued labs (FIFO) into free capacity and start them."""
    promoted: list[str] = []
    with _Txn() as c:
        free = max_concurrent_labs() - _holding_count(c)
        if free > 0:
            for r in c.execute("SELECT lab_id FROM student_labs WHERE state='queued' ORDER BY id LIMIT ?",
                               (free,)).fetchall():
                c.execute("UPDATE student_labs SET state='provisioning', boot=?, updated_at=? WHERE lab_id=?",
                          (_BOOT, time.time(), r["lab_id"]))
                promoted.append(r["lab_id"])
    for lab_id in promoted:
        _dispatch(_provision, lab_id)
    return promoted


# ----------------------------------------------------------------------------- sweep (TTL, sessions, reaper)

def sweep(now: float | None = None, *, reap: bool = True) -> dict[str, Any]:
    """One periodic pass: recover rows left by an earlier process, expire labs past their TTL, stop labs
    whose student has no live session, retry failed teardowns, run the owner-token orphan reaper and
    fill free capacity from the queue."""
    if not _SWEEP_LOCK.acquire(blocking=False):
        return {"skipped": "sweep already running"}
    try:
        now = time.time() if now is None else now
        report: dict[str, Any] = {"recovered": [], "expired": [], "session_ended": [], "retried": [],
                                  "reaper": None, "promoted": []}
        live = ",".join("?" * len(LIVE_STATES))
        with _Txn() as c:
            rows = [dict(r) for r in c.execute(f"SELECT * FROM student_labs WHERE state IN ({live})",
                                               LIVE_STATES).fetchall()]
        for r in rows:
            if r["state"] in {"provisioning", "stopping"} and r["boot"] != _BOOT:
                # The process that ran this operation is gone: whatever it left must be torn down.
                _update(r["lab_id"], state="teardown_failed", stop_requested=1,
                        stop_reason=r["stop_reason"] or "api_restart")
                report["recovered"].append(r["lab_id"])
            elif r["state"] == "ready" and r["expires_at"] is not None and r["expires_at"] <= now:
                _request_stop(r["student_id"], "ttl")
                report["expired"].append(r["lab_id"])
            elif r["state"] in {"queued", "ready", "provisioning"} and not store_auth.has_live_session(r["student_id"]):
                _request_stop(r["student_id"], "session_ended")
                report["session_ended"].append(r["lab_id"])
        with _Txn() as c:
            retry = [dict(r) for r in c.execute(
                "SELECT * FROM student_labs WHERE state='teardown_failed' AND cleanup_attempts < ?",
                (_MAX_CLEANUP_ATTEMPTS,)).fetchall()]
        for r in retry:
            _dispatch(_teardown, r["lab_id"])
            report["retried"].append(r["lab_id"])
        if reap and not service_problems():
            with _BACKEND_LOCK:
                try:
                    result = _backend().reap_orphans(apply=reaper_apply())
                    report["reaper"] = {"ok": result.get("ok"), "apply": result.get("apply"),
                                        "orphans": [o.get("vmid") for o in result.get("orphans", [])]}
                except Exception as exc:
                    report["reaper"] = {"ok": False, "error": type(exc).__name__}
        report["promoted"] = _promote_queue()
        return report
    finally:
        _SWEEP_LOCK.release()


_SWEEPER: threading.Thread | None = None
_SWEEPER_STOP = threading.Event()


def start_sweeper() -> None:
    """Start the periodic sweep thread once per process (CR_LAB_SWEEPER=false disables it)."""
    global _SWEEPER
    if os.getenv("CR_LAB_SWEEPER", "true").strip().lower() == "false":
        return
    if _SWEEPER is not None and _SWEEPER.is_alive():
        return
    _SWEEPER_STOP.clear()

    def loop() -> None:
        while not _SWEEPER_STOP.wait(sweep_seconds()):
            try:
                sweep()
            except Exception:
                log.exception("lab sweep failed")

    _SWEEPER = threading.Thread(target=loop, name="cr-lab-sweeper", daemon=True)
    _SWEEPER.start()


def stop_sweeper() -> None:
    _SWEEPER_STOP.set()
