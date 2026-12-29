"""Per-student lab provisioning (student-platform Phase 4).

Each logged-in student gets their OWN zero-NIC (analysis-mode) worker for their assigned scenario. This
module adds the per-student layer ON TOP of the reviewed Proxmox backend; it never reimplements
placement, isolation or teardown:

  * The VMID (900100-900999) comes from ``ProxmoxBackend.up()`` in its default analysis mode: the
    reservation DB (``pve_worker_reservations``, PK vmid, UNIQUE(scenario_id, host_id)) under the
    backend's placement lock. The worker has no network interface at all.
  * Each student's lab uses its own backend ``host_id`` (``lab-s<student_id>``), so N students on the
    same scenario hold N distinct reservations, and the same student can never hold two.
  * Students reach their lab only through the in-browser terminal (``exec_in_lab``), which runs each
    command through ``ProxmoxBackend.guest_exec`` (QEMU guest agent). guest_exec rechecks ownership and
    verified isolation on every call. There is no SSH, bastion or access network.
  * Teardown is ``ProxmoxBackend.down`` (verified), with ``recover_down`` as the fallback; the periodic
    sweep also runs the owner-token ``reap_orphans``.

With ``CR_PVE_KALI_ENABLED=true`` new labs use the ``kali-lab`` mode instead: a Kali VM (the student's terminal)
and a Target VM on one isolated /30. The mode is stored per lab, so a lab is always torn down the way it was built.

This module's own state (``labs.db``, table ``student_labs``) records per-student ownership
(student, scenario, vmid, reservation generation, lab nonce) and lifecycle. The access_ip, ssh_port,
bastion_* and key_* columns are left from the earlier SSH design and are no longer written:

    queued -> provisioning -> ready -> stopping -> stopped
                     \\-> error            \\-> teardown_failed (cleanup retried by the sweep)

A partial UNIQUE index allows at most one live lab per student (idempotent start). Live labs that
hold a worker count against ``CR_MAX_CONCURRENT_LABS``; beyond it a start is queued (FIFO) or, with
``CR_LAB_QUEUE=false``, rejected.

Backend calls are serialized in this process (``_BACKEND_LOCK``): the backend holds an EXCLUSIVE
SQLite transaction for a whole deployment (minutes) and a second caller would otherwise fail on the
60 s busy timeout. Students are still admitted in parallel; workers are built one after another.
Terminal commands take the same lock (bounded wait) and a per-lab lock, so one student's commands never
overlap and never race their own teardown.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable

import yaml

from app import config, store, store_auth
from app.flags.scrub import placement_context, scrub_text

log = logging.getLogger(__name__)

_DB = config.DATA_DIR / "labs.db"
_LOCK = threading.RLock()            # this module's SQLite writes
_BACKEND_LOCK = threading.Lock()     # one backend operation at a time (see module docstring)
_SWEEP_LOCK = threading.Lock()
_BOOT = secrets.token_hex(8)         # rows touched by an earlier API process are recovered by the sweep
_EXEC_LOCKS: dict[str, threading.Lock] = {}   # lab_id -> lock: one terminal command at a time per lab
_EXEC_LOCKS_GUARD = threading.Lock()
_FUTURES: set[Future] = set()
_FUTURES_LOCK = threading.Lock()
_EXECUTOR: ThreadPoolExecutor | None = None

LIVE_STATES = ("queued", "provisioning", "ready", "stopping", "teardown_failed")
HOLDING_STATES = ("provisioning", "ready", "stopping", "teardown_failed")   # count against capacity
ALL_STATES = LIVE_STATES + ("stopped", "error")
_MAX_CLEANUP_ATTEMPTS = 5
EXEC_MAX_COMMAND = 4096              # characters in one terminal command line
EXEC_MAX_OUTPUT = 64 * 1024          # characters kept of stdout and of stderr
EXEC_TIMEOUT = 30                    # seconds the guest agent may run one command
EXEC_LOCK_WAIT = 20                  # seconds a command waits for the backend before "lab_busy"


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
    limit = MAX_WORKER_VMS // 2 if kali_labs_enabled() else MAX_WORKER_VMS     # a kali-lab holds two VMs
    return min(limit, _int_env("CR_MAX_CONCURRENT_LABS", 3, 1, MAX_WORKER_VMS))


KALI_LAB = "kali-lab"


def kali_labs_enabled() -> bool:
    return os.getenv("CR_PVE_KALI_ENABLED", "").strip().lower() == "true"


def lab_ttl_seconds() -> int:
    return _int_env("CR_LAB_TTL_SECONDS", 2 * 3600, 300, 24 * 3600)


def queue_enabled() -> bool:
    return os.getenv("CR_LAB_QUEUE", "true").strip().lower() != "false"


def sweep_seconds() -> int:
    return _int_env("CR_LAB_SWEEP_SECONDS", 60, 5, 3600)


def reaper_apply() -> bool:
    return os.getenv("CR_LAB_REAPER_APPLY", "true").strip().lower() != "false"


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
    if kali_labs_enabled():
        from app.deploy.backends.pve_access import AccessError, KaliLabSettings
        try:
            KaliLabSettings.from_env().validate()
        except AccessError as exc:
            problems.append(str(exc))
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
    columns = {str(row[1]) for row in c.execute("PRAGMA table_info(student_labs)").fetchall()}
    for column, definition in (("deploy_mode", "TEXT NOT NULL DEFAULT 'analysis'"), ("target_vmid", "INTEGER"),
                               ("target_ip", "TEXT"), ("target_ports_json", "TEXT")):
        if column not in columns:
            try:
                c.execute(f"ALTER TABLE student_labs ADD COLUMN {column} {definition}")
            except sqlite3.OperationalError as exc:        # another process added it first
                if "duplicate column" not in str(exc).lower():
                    raise
    # Hard guarantees even if application logic were wrong: one live lab per student, and no two
    # live labs on the same VMID. (The access_ip index is from the SSH design; the column stays NULL.)
    c.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS student_labs_one_live ON student_labs(student_id) "
              f"WHERE state IN ({live})")
    c.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS student_labs_live_vmid ON student_labs(vmid) "
              f"WHERE vmid IS NOT NULL AND state IN ({live})")
    c.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS student_labs_live_ip ON student_labs(access_ip) "
              f"WHERE access_ip IS NOT NULL AND state IN ({live})")
    c.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS student_labs_live_target ON student_labs(target_vmid) "
              f"WHERE target_vmid IS NOT NULL AND state IN ({live})")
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
    # Whatever text is kept with a lab (a backend error, a cleanup error) never holds a flag or its place,
    # in a pattern or in plain words: the lab's own scenario says which words name the place.
    if any(isinstance(value, str) for value in fields.values()):
        with _Txn() as c:
            known = c.execute("SELECT scenario_id FROM student_labs WHERE lab_id=?", (lab_id,)).fetchone()
        with placement_context(known["scenario_id"] if known else None):
            fields = {key: scrub_text(value) if isinstance(value, str) else value for key, value in fields.items()}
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


def _is_attacker_host(host: dict[str, Any]) -> bool:
    return "attacker" in str(host.get("role", "")).casefold()


def _target_ports(scenario_id: str, compose: str, ir: Any = None) -> list[dict[str, Any]]:
    """Ports the Target VM publishes to Kali: only what the approved plan lets the attacker reach.

    Services the plan keeps internal are not published. All containers share the Target's one address, so a
    second service on the same port gets the next free port from 20000. ``ir`` is the scenario version the
    Compose was taken with; a deployment passes it so that ports, Compose and approval are one version."""
    plan = ((store.get(scenario_id) if ir is None else ir) or {}).get("environment_plan") or {}
    services = set((yaml.safe_load(compose) or {}).get("services") or {})
    hosts = [h for h in plan.get("hosts") or [] if isinstance(h, dict) and h.get("id")]
    attackers = {h["id"] for h in hosts if _is_attacker_host(h)}
    targets = {h["id"]: h for h in hosts if h["id"] not in attackers and h["id"] in services}
    wanted = [(c.get("to_host"), c.get("port"), c.get("protocol") or "tcp") for c in plan.get("connections") or []
              if isinstance(c, dict) and c.get("from_host") in attackers and c.get("to_host") in targets]
    if not wanted:
        vantage = {n for h in hosts if h["id"] in attackers for n in h.get("networks") or []}
        wanted = [(host_id, svc.get("port"), svc.get("protocol") or "tcp") for host_id, host in targets.items()
                  if vantage & set(host.get("networks") or []) for svc in host.get("services") or []]
    ports: list[dict[str, Any]] = []
    taken: set[tuple[int, str]] = set()
    for service, port, protocol in dict.fromkeys(wanted):
        if isinstance(port, bool) or not isinstance(port, int):
            continue
        published = port if (port, protocol) not in taken else next(
            p for p in range(20000, 65536) if (p, protocol) not in taken)
        taken.add((published, protocol))
        ports.append({"service": service, "port": port, "published": published, "protocol": protocol})
    if not ports:
        raise LabError("not_ready", "the lab has no target service that the attacker can reach", 409)
    return ports


_ATTACKER_SERVICE = "attacker"


def _target_hint(scenario_id: str) -> dict[str, Any]:
    """Services that share a network with the scenario's attacker service."""
    hint: dict[str, Any] = {"scenario_name": None, "targets": []}
    try:
        ir = store.get(scenario_id)
        hint["scenario_name"] = (ir or {}).get("name") if isinstance(ir, dict) else None
    except Exception:
        pass
    try:
        from app.iac.generator import get_generated
        services = (yaml.safe_load(get_generated(scenario_id)["compose"]) or {}).get("services") or {}
        attacker_name = _ATTACKER_SERVICE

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

def ready_lab_id(student_id: int) -> str | None:
    """The id of the student's lab that is ready and not being stopped; None otherwise. Flag scoring asks
    this: a flag scores only while the lab it was planted in is the student's live lab."""
    with _Txn() as c:
        row = _live_row(c, student_id)
    return row["lab_id"] if row and row["state"] == "ready" and not row["stop_requested"] else None


def _refuse_unapproved(approved: dict[str, Any] | None) -> dict[str, Any] | None:
    """Raises LabError when the exercise uses the planted flag but its placement is not approved (any more,
    or the plan carries no flag contract): such a lab could never be scored, so it is not built."""
    from app.flags import planter
    if approved is not None and approved["state"] != "ready" and approved["error_code"] == planter.E_NOT_APPROVED:
        raise LabError("not_ready", "the exercise is not approved for labs yet; ask your instructor", 409)
    return approved


def _deployment_inputs(scenario_id: str) -> tuple[str, dict[str, Any] | None, Any]:
    """(Compose to deploy, flag approval, that scenario version) from ONE version of the scenario.

    The Compose handed to ``up``, the plan its placement belongs to and the approval are read together; a
    scenario that changes while they are read is read again, and one that keeps changing builds no lab."""
    from app.flags import planter
    try:
        compose, approved, ir = planter.deployment_snapshot(scenario_id, lambda: _compose_for(scenario_id))
    except planter.SnapshotChanged:
        raise LabError("not_ready", "the lab environment changed while it was being prepared; try again", 409) from None
    return compose, _refuse_unapproved(approved), ir


def start_lab(student_id: int, scenario_id: str | None = None) -> dict[str, Any]:
    """Provision the student's assigned lab. Idempotent: an existing live lab is returned as is."""
    with _Txn() as c:
        existing = _live_row(c, student_id)
    if existing:
        if existing["state"] == "ready" and not existing["stop_requested"]:
            _schedule_recheck(existing["lab_id"])
        return lab_view(student_id)
    problems = service_problems()
    if problems:
        log.warning("lab service unavailable: %s", "; ".join(problems))
        raise LabError("service_unavailable", "the lab service is not available", 503)
    scenario_id = _assigned_scenario(student_id, scenario_id)
    # Fail fast when the environment is not prepared or the planted exercise is not approved.
    compose, _, snapshot_ir = _deployment_inputs(scenario_id)
    deploy_mode = KALI_LAB if kali_labs_enabled() else "analysis"
    if deploy_mode == KALI_LAB:
        _target_ports(scenario_id, compose, snapshot_ir)
    now = time.time()
    lab_id = secrets.token_hex(8)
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
                c.execute("INSERT INTO student_labs(lab_id, student_id, scenario_id, host_id, state, boot, "
                          "created_at, updated_at, deploy_mode) VALUES(?,?,?,?,?,?,?,?,?)",
                          (lab_id, student_id, scenario_id, host_id_for(student_id), state, _BOOT, now, now,
                           deploy_mode))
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
        _end_flag_round(dispatch)        # from this moment the lab's flag no longer scores
        _dispatch(_teardown, dispatch)   # the terminal already refuses: the lab is no longer 'ready'



def lab_view(student_id: int) -> dict[str, Any]:
    """What the student sees: lab state and timing. No VM, network or backend details."""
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
    view["terminal_ready"] = state == "ready"
    if state == "ready":
        view["target_hint"] = _target_hint(row["scenario_id"])
    return view


def list_live() -> list[dict[str, Any]]:
    """Every live lab for the instructor view."""
    live = ",".join("?" * len(LIVE_STATES))
    with _Txn() as c:
        rows = [dict(r) for r in c.execute(f"SELECT * FROM student_labs WHERE state IN ({live}) ORDER BY id",
                                           LIVE_STATES).fetchall()]
        positions = {r["lab_id"]: _queue_position(c, r) for r in rows}
    users = {u["id"]: u["username"] for u in store_auth.list_users("student")}
    return [{"lab_id": r["lab_id"], "student_id": r["student_id"], "username": users.get(r["student_id"]),
             "scenario_id": r["scenario_id"], "state": r["state"], "stop_requested": bool(r["stop_requested"]),
             "stop_reason": r["stop_reason"], "vmid": r["vmid"], "generation_id": r["generation_id"],
             "queue_position": positions[r["lab_id"]], "created_at": r["created_at"], "ready_at": r["ready_at"],
             "expires_at": r["expires_at"], "error": r["error"], "cleanup_attempts": r["cleanup_attempts"],
             "flag": _flag_summary(r["lab_id"])}
            for r in rows]


def _flag_summary(lab_id: str) -> dict[str, Any] | None:
    """State of the lab's flag round for the instructor view. No flag value exists in it."""
    try:
        from app.flags import planter, rounds
        return planter.summary(rounds.for_lab(lab_id))
    except Exception:
        return None


def capacity() -> dict[str, Any]:
    with _Txn() as c:
        holding = _holding_count(c)
        queued = int(c.execute("SELECT COUNT(*) FROM student_labs WHERE state='queued'").fetchone()[0])
    return {"max_concurrent_labs": max_concurrent_labs(), "in_use": holding, "queued": queued,
            "queue_enabled": queue_enabled()}


# ----------------------------------------------------------------------------- student briefing

def _text(*values: Any) -> str:
    return next((v.strip() for v in values if isinstance(v, str) and v.strip()), "")


def lab_brief(student_id: int) -> dict[str, Any]:
    """Briefing, attack box and targets of the caller's OWN live kali-lab, looked up by student id only.

    Without a live lab the briefing is null and there are no targets. A lab in analysis mode has no Kali VM,
    so there is no brief for it."""
    with _Txn() as c:
        row = _live_row(c, student_id)
    if (row["deploy_mode"] != KALI_LAB) if row else not kali_labs_enabled():
        raise LabError("no_brief", "this lab has no attack machine briefing", 404)
    brief: dict[str, Any] = {
        "briefing": None, "targets": [],
        "attacker": {"kind": "kali", "label": "Kali Linux", "access": "web-terminal", "note": ""}}
    if row is None:
        return brief
    ir = store.get(row["scenario_id"]) or {}
    exercise = store_auth.get_exercise(row["scenario_id"]) or {}
    actions = [a for a in ir.get("actions") or [] if isinstance(a, dict) and _text(a.get("name"))]
    last = actions[-1] if actions else {}
    title = _text(exercise.get("title"), ir.get("name"), row["scenario_id"])
    brief["briefing"] = {
        "title": title,
        "scenario": _text(exercise.get("description"), ir.get("story"), ir.get("summary"), ir.get("description"), title),
        "objective": _text(ir.get("objective"), last.get("description"), last.get("name"), title),
        "difficulty": exercise.get("difficulty") or "medium"}
    if row["target_ports_json"]:
        ports = json.loads(row["target_ports_json"])        # what was really published
    else:
        try:
            ports = _target_ports(row["scenario_id"], _compose_for(row["scenario_id"]))
        except LabError:
            ports = []
    ready = row["state"] == "ready" and not row["stop_requested"]
    status = "up" if ready else ("provisioning" if row["state"] in {"queued", "provisioning"}
                                 and not row["stop_requested"] else "down")
    ir_hosts = {h.get("id"): h for h in ir.get("hosts") or [] if isinstance(h, dict)}
    versions = {s.get("name"): s.get("version") for s in ir.get("services") or [] if isinstance(s, dict)}
    for host in (ir.get("environment_plan") or {}).get("hosts") or []:
        mine = [p for p in ports if p["service"] == host.get("id")]
        if not mine:
            continue
        names = {(s.get("port"), s.get("protocol") or "tcp"): s.get("name") for s in host.get("services") or []}
        shown = []
        for p in mine:
            name = _text(names.get((p["port"], p["protocol"])))
            # The version that really runs wins over the version the report states.
            version = _text(host.get("deployed_version"), None if host.get("substitute_for") else versions.get(name))
            shown.append({"port": p["published"], "proto": p["protocol"], "service": name or "unknown",
                          **({"version": version} if version else {})})
        brief["targets"].append({
            "id": host["id"], "name": _text(ir_hosts.get(host["id"], {}).get("name"), host["id"]),
            "role": _text(host.get("role")), "ip": row["target_ip"] if ready else None,
            "ports": shown, "status": status})
    if actions:
        brief["hints"] = [{"step": i, "text": _text(a["name"])} for i, a in enumerate(actions, start=1)]
    return brief


# ----------------------------------------------------------------------------- in-browser terminal

def _exec_lock(lab_id: str) -> threading.Lock:
    with _EXEC_LOCKS_GUARD:
        return _EXEC_LOCKS.setdefault(lab_id, threading.Lock())


def _clip(value: Any) -> str:
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    return text if len(text) <= EXEC_MAX_OUTPUT else text[:EXEC_MAX_OUTPUT] + "\n[output truncated]\n"


def _exec_host_id(row: dict[str, Any]) -> str:
    host_id = host_id_for(row["student_id"])
    if row["deploy_mode"] != KALI_LAB:
        return host_id
    from app.deploy.backends.pve_access import ROLE_ATTACKER, kali_vm_host_ids
    return kali_vm_host_ids(host_id)[ROLE_ATTACKER]


def exec_in_lab(student_id: int, command_line: str) -> dict[str, Any]:
    """Run one shell command line in the caller's OWN ready lab worker through the guest agent.

    Only the owning student's (scenario, vmid, host_id) is ever passed to the backend; guest_exec
    rechecks the active reservation, worker ownership and verified isolation on every call. In a kali-lab
    the recorded vmid is the Kali VM; the Target VM is never a command destination.
    """
    if not isinstance(command_line, str) or not command_line.strip():
        raise LabError("bad_command", "the command is empty", 400)
    if len(command_line) > EXEC_MAX_COMMAND:
        raise LabError("bad_command", f"the command is longer than {EXEC_MAX_COMMAND} characters", 400)
    if "\x00" in command_line:
        raise LabError("bad_command", "the command contains a NUL character", 400)
    with _Txn() as c:
        row = _live_row(c, student_id)
    if row is None or row["state"] != "ready" or row["stop_requested"] or not isinstance(row["vmid"], int):
        raise LabError("lab_not_ready", "your lab is not ready", 409)
    lab_id = row["lab_id"]
    lab_lock = _exec_lock(lab_id)
    if not lab_lock.acquire(blocking=False):
        raise LabError("exec_busy", "another command is still running in your lab", 409)
    try:
        # The backend lock also orders this command against this lab's own teardown.
        if not _BACKEND_LOCK.acquire(timeout=EXEC_LOCK_WAIT):
            raise LabError("lab_busy", "the lab service is busy; try again", 503)
        try:
            current = _row(lab_id)       # re-check: a stop may have arrived while waiting
            if (current is None or current["state"] != "ready" or current["stop_requested"]
                    or current["student_id"] != student_id or current["vmid"] != row["vmid"]):
                raise LabError("lab_not_ready", "your lab is not ready", 409)
            try:
                result = _backend().guest_exec(row["scenario_id"], vmid=int(row["vmid"]),
                                               host_id=_exec_host_id(current),
                                               command=["/bin/sh", "-lc", command_line], timeout=EXEC_TIMEOUT)
            except Exception as exc:
                log.warning("lab %s terminal command failed: %s", lab_id, type(exc).__name__)
                if "exceeded timeout" in str(exc):
                    raise LabError("exec_timeout", f"the command did not finish in {EXEC_TIMEOUT} seconds",
                                   504) from None
                raise LabError("exec_failed", "the command could not run in your lab", 502) from None
        finally:
            _BACKEND_LOCK.release()
    finally:
        lab_lock.release()
    if not isinstance(result, dict):
        raise LabError("exec_failed", "the command could not run in your lab", 502)
    try:
        exitcode = int(result.get("exitcode"))
    except (TypeError, ValueError):
        exitcode = -1
    return {"stdout": _clip(result.get("stdout")), "stderr": _clip(result.get("stderr")), "exitcode": exitcode}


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
    known = _row(lab_id)
    with placement_context(known["scenario_id"] if known else None):
        _provision_in_context(lab_id)


def _provision_in_context(lab_id: str) -> None:
    row = _row(lab_id)
    if row is None or row["state"] != "provisioning":
        return
    _update(lab_id, boot=_BOOT, started_at=time.time())
    scenario_id, host_id, kali = row["scenario_id"], row["host_id"], row["deploy_mode"] == KALI_LAB
    outcome: dict[str, Any]
    backend = None
    try:
        with _BACKEND_LOCK:
            # Waiting for the lock can take minutes (other labs build first): re-check the stop request.
            if (_row(lab_id) or {}).get("stop_requested"):
                raise _StoppedEarly()
            backend = _backend()
            # After the queue, right before the lab is built, in one read: the Compose that is deployed,
            # the ports published from it and what is approved for the flag all belong to one version of
            # the scenario. A planted exercise without a valid approval builds no lab.
            compose, approved_flag, snapshot_ir = _deployment_inputs(scenario_id)
            digest = hashlib.sha256(compose.encode("utf-8")).hexdigest()
            ports = _target_ports(scenario_id, compose, snapshot_ir) if kali else None
            if ports:
                _update(lab_id, target_ports_json=json.dumps(ports))
            # Default deploy mode (analysis): a zero-NIC worker. No access network, no SSH.
            mode = {"deploy_mode": KALI_LAB, "target_ports": ports} if kali else {}
            outcome = backend.up(scenario_id, compose, host_id=host_id, attach_lab_network=False,
                                 compose_sha256=digest, **mode)
            if not isinstance(outcome, dict):
                outcome = {"ok": False, "state": "failed", "error": "backend returned invalid data"}
            outcome.pop("access", None)      # never stored or shown, should a backend ever return one
            success = outcome.get("ok") is True and outcome.get("state") == "running"
            if success:
                # Same independent re-check the manager does after an analysis deploy.
                from app.deploy import manager
                checks = [(outcome.get("vmid"), host_id)]
                if kali:
                    from app.deploy.backends.pve_access import ROLE_ATTACKER, ROLE_TARGET, kali_vm_host_ids
                    vm_hosts = kali_vm_host_ids(host_id)
                    checks = [(outcome.get("vmid"), vm_hosts[ROLE_ATTACKER]),
                              (outcome.get("target_vmid"), vm_hosts[ROLE_TARGET])]
                for check_vmid, check_host in checks:
                    isolation = manager._proxmox_isolation_report(scenario_id, check_vmid, check_host,
                                                                  backend=backend)
                    if not isolation.get("isolated"):
                        success = False
                        outcome.update(ok=False, state="failed", isolation_failed=True,
                                       error=isolation.get("error") or "lab isolation was not confirmed")
                        break
            # The lab's nonces pin the flag planter to this exact lab. Never stored, also not on failure.
            lab_nonce, creation_nonce = outcome.pop("lab_nonce", None), outcome.pop("creation_nonce", None)
            if success:
                # Still under the backend lock, after isolation is proven and before the lab is handed out.
                outcome["flag"] = _plant_flag(row, outcome, backend, lab_nonce if kali else creation_nonce,
                                              approved_flag, compose)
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
               "generation_id": outcome.get("generation_id"), "deploy_mode": row["deploy_mode"],
               "result": {k: v for k, v in outcome.items() if k not in {"containers", "plan"}}}
    if success and vmid is None:
        success = False
        outcome.update(ok=False, state="failed", error="backend returned no worker id")
    if success:
        now = time.time()
        expires = now + lab_ttl_seconds()
        try:
            _update(lab_id, state="ready", vmid=vmid, generation_id=outcome.get("generation_id"),
                    ready_at=now, expires_at=expires,
                    **({"target_vmid": outcome["target_vmid"], "target_ip": outcome["target_ip"]} if kali else {}))
        except Exception as exc:
            # The worker runs but we could not record it: never hand it out; tear it down.
            _update(lab_id, state="stopping", vmid=vmid, stop_requested=1, stop_reason="record_failed",
                    error=f"could not record lab ownership ({type(exc).__name__})")
            _audit(scenario_id, "lab_up", "failed", {**details, "error": "ownership record failed"})
            _teardown(lab_id)
            return
        _audit(scenario_id, "lab_up", "running", details)
        # A stop that arrived while the worker was being built is honoured now.
        with _Txn() as c:
            claimed = c.execute("UPDATE student_labs SET state='stopping', updated_at=? WHERE lab_id=? "
                                "AND state='ready' AND stop_requested=1", (time.time(), lab_id)).rowcount == 1
        if claimed:
            _teardown(lab_id)
        return

    # Failure: the backend cleans up after itself; prove nothing is left before releasing the slot.
    error = scrub_text(str(outcome.get("error") or outcome.get("state") or "lab deployment failed"))
    _update(lab_id, error=error, error_code=_error_code(outcome))   # vmid stays in the audit record only
    cleanup = _cleanup(scenario_id, host_id, backend, deploy_mode=row["deploy_mode"])
    details["cleanup"] = cleanup
    if cleanup.get("ok"):
        _finish(lab_id, "error")
    else:
        _update(lab_id, state="teardown_failed", cleanup_attempts=1)
    _audit(scenario_id, "lab_up", "failed", details)
    _promote_queue()


def _plant_flag(row: dict[str, Any], outcome: dict[str, Any], backend: Any, nonce: Any,
                approved: dict[str, Any] | None, compose: str) -> dict[str, Any] | None:
    """Plant, in THIS student's lab, what was approved right before it was built.

    The lab is pinned by what this ``up`` returned: VMID, reservation generation, nonce (hashed at once)
    and Compose digest. A kali-lab plants in the Target VM's container (its own VMID, generation and the lab
    nonce); the student's terminal still reaches only Kali. The lab is handed out whatever the result: a lab
    can run with a flag that is failed, unsupported or unknown, and scoring then stays closed for it.
    """
    try:
        from app.flags import planter
        common = {"backend": "proxmox", "scenario_id": row["scenario_id"], "lab_id": row["lab_id"],
                  "owner_kind": "student", "owner_id": int(row["student_id"]), "deploy_mode": row["deploy_mode"],
                  "transport": backend, "nonce_sha256": planter.nonce_digest(nonce),
                  "compose_sha256": outcome.get("compose_sha256") if isinstance(outcome.get("compose_sha256"), str)
                  else None,
                  "services": frozenset((yaml.safe_load(compose) or {}).get("services") or {}),
                  # The version this lab was really built from; it must be the one the approval covers.
                  "ir_version": (approved or {}).get("ir_version"),
                  "compose_source_sha256": hashlib.sha256(compose.encode("utf-8")).hexdigest()}
        if row["deploy_mode"] == KALI_LAB:
            from app.deploy.backends.pve_access import ROLE_TARGET, kali_vm_host_ids
            context = planter.LabContext(
                **common, role="target", vmid=outcome.get("target_vmid"),
                host_id=kali_vm_host_ids(row["host_id"])[ROLE_TARGET],
                generation_id=outcome.get("target_generation_id"), lab_host_id=row["host_id"])
        else:
            context = planter.LabContext(**common, role="worker", vmid=outcome.get("vmid"), host_id=row["host_id"],
                                         generation_id=outcome.get("generation_id"))
        return planter.summary(planter.plant_lab(context, approved))
    except Exception as exc:
        log.warning("lab %s flag planting failed: %s", row["lab_id"], type(exc).__name__)
        return {"round_id": None, "state": "unknown", "placement_verified": False, "error_code": "state_not_recorded"}


_RECHECKS: set[str] = set()


def _schedule_recheck(lab_id: str) -> None:
    """A ready lab was asked for again: its containers may have restarted since the flag was read back.

    The old read-back stops counting AT ONCE (scoring is closed), and one background job plants and reads
    back again. Repeated requests while that job is pending add nothing."""
    with _FUTURES_LOCK:
        if lab_id in _RECHECKS:
            return
        _RECHECKS.add(lab_id)
    try:
        from app.flags import planter
        # Durably void first. If even that cannot be written, the re-check does not start: the lab is not
        # touched while its old read-back still counts.
        planter.invalidate(lab_id, planter.E_RECHECK)
    except Exception as exc:
        log.warning("lab %s flag could not be voided for a re-check, which was not started: %s", lab_id,
                    type(exc).__name__)
        with _FUTURES_LOCK:
            _RECHECKS.discard(lab_id)
        return
    _dispatch(_recheck_flag, lab_id)


def _recheck_flag(lab_id: str) -> None:
    known = _row(lab_id)
    with placement_context(known["scenario_id"] if known else None):
        _recheck_flag_in_context(lab_id)


def _recheck_flag_in_context(lab_id: str) -> None:
    """Plant and read back again in a lab that is already ready, from what its round recorded."""
    try:
        from app.flags import planter
        with _BACKEND_LOCK:
            row = _row(lab_id)
            if row is None or row["state"] != "ready" or row["stop_requested"]:
                return
            vmid = row["target_vmid"] if row["deploy_mode"] == KALI_LAB else row["vmid"]
            planter.replant_lab(lab_id, transport=_backend(), vmid=vmid)
    except Exception as exc:
        log.warning("lab %s flag re-check failed: %s", lab_id, type(exc).__name__)
    finally:
        with _FUTURES_LOCK:
            _RECHECKS.discard(lab_id)


def instance_removed(lab_id: str, vmid: int) -> str | None:
    """An operator recovery removed the VM (for a kali-lab: both VMs) of this student lab. Bring the lab's
    own record in line: stop it, or give its exhausted teardown a new start. The ordinary teardown then finds
    nothing left and closes the lab.

    The lab is named by its id, taken from the flag round of the removed VM instance (VMID and reservation
    generation); the VMID is only checked against it. A newer lab at the same VMID is another lab id and is
    never touched. Safe to call again. Returns the lab id, or None when that lab is not live any more."""
    live = ",".join("?" * len(LIVE_STATES))
    with _Txn() as c:
        row = c.execute(f"SELECT * FROM student_labs WHERE lab_id=? AND (vmid=? OR target_vmid=?) "
                        f"AND state IN ({live})", (lab_id, vmid, vmid, *LIVE_STATES)).fetchone()
    if row is None:
        return None
    if row["state"] == "stopping":
        return row["lab_id"]              # a teardown is on its way; the lab counts as open until it is done
    if row["state"] in {"ready", "teardown_failed"}:
        # Nothing of the lab is left on the farm. Its teardown is run here, not in the background, so that
        # the caller can read the lab as closed when this returns (and as still open when it could not be
        # closed). A lab that is ready is taken out of use first, exactly as a stop request does.
        with _Txn() as c:
            c.execute("UPDATE student_labs SET state=?, stop_requested=1, stop_reason=COALESCE(stop_reason, ?), "
                      "cleanup_attempts=0, boot=?, updated_at=? WHERE lab_id=?",
                      ("stopping" if row["state"] == "ready" else "teardown_failed", "operator_recovery", _BOOT,
                       time.time(), lab_id))
        _end_flag_round(lab_id)
        _teardown(lab_id)
    else:
        _request_stop(row["student_id"], "operator_recovery")
    return row["lab_id"]


def lab_still_holds(lab_id: str, vmid: int) -> bool:
    """True until this lab's own record is in an end state (``stopped`` or ``error``).

    Every other state is open: ready, queued, being built, a teardown that gave up, and also ``stopping``.
    A teardown that has only been started proves nothing; if the API stopped now, the lab would stay as it
    is. ``stopped`` is written only after the verified cleanup."""
    with _Txn() as c:
        row = c.execute("SELECT state FROM student_labs WHERE lab_id=? AND (vmid=? OR target_vmid=?)",
                        (lab_id, vmid, vmid)).fetchone()
    return row is not None and row["state"] in LIVE_STATES


def retry_cleanup(lab_id: str) -> dict[str, Any]:
    """Operator action: give a lab whose teardown ran out of attempts a new set and start one now.

    Nothing is released by this itself: the teardown is the ordinary verified one, and it still refuses a
    lab with an unresolved flag operation."""
    with _Txn() as c:
        row = c.execute("SELECT * FROM student_labs WHERE lab_id=?", (lab_id,)).fetchone()
        if row is None or row["state"] != "teardown_failed":
            return {"found": row is not None, "retried": False, "state": row["state"] if row else None}
        c.execute("UPDATE student_labs SET cleanup_attempts=0, boot=?, updated_at=? WHERE lab_id=?",
                  (_BOOT, time.time(), lab_id))
    _dispatch(_teardown, lab_id)
    return {"found": True, "retried": True, "state": "teardown_failed"}


def _end_flag_round(lab_id: str) -> None:
    try:
        from app.flags import rounds
        rounds.end_lab(lab_id)
    except Exception:
        log.warning("could not close the flag round of lab %s", lab_id)


def _held_reservation(backend: Any, scenario_id: str, host_id: str) -> dict[str, Any] | None:
    """This lab's durable backend reservation, read under the backend's own placement lock."""
    from app.deploy.backends.proxmox import _placement_lock, _reservations
    with _placement_lock(backend.settings.reservation_db) as db:
        return next((dict(h) for h in _reservations(db)
                     if h["scenario_id"] == scenario_id and h["host_id"] == host_id), None)


def _cleanup(scenario_id: str, host_id: str, backend: Any = None, *, deploy_mode: str = "analysis") -> dict[str, Any]:
    """Verified teardown of whatever this lab still holds.

    Keyed on THIS lab's reservation (scenario_id, host_id), not on the scenario: other students may
    hold workers of the same scenario. No reservation means nothing of this lab is held; a worker
    without any reservation is an orphan that the owner-token reaper in sweep() removes.
    """
    with _BACKEND_LOCK:
        try:
            backend = backend or _backend()
            if deploy_mode == KALI_LAB:
                # Both VMs and the /30; ok only when both VMs are proven gone.
                result = backend.down_kali_lab(scenario_id, host_id=host_id)
                ok = isinstance(result, dict) and result.get("ok") is True
                return {"ok": ok, "method": "down_kali_lab",
                        **({} if ok else {"error": (result or {}).get("error") or "teardown not confirmed"})}
            held = _held_reservation(backend, scenario_id, host_id)
        except Exception as exc:
            return {"ok": False, "error": f"backend unavailable: {type(exc).__name__}"}
        if held is None:
            return {"ok": True, "method": "none", "state": "no_reservation"}
        vmid = held["vmid"]
        try:
            result = backend.down(scenario_id, vmid=vmid, host_id=host_id)
            if isinstance(result, dict) and result.get("ok") is True:
                return {"ok": True, "method": "down", "vmid": vmid}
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
    with _EXEC_LOCKS_GUARD:
        _EXEC_LOCKS.pop(lab_id, None)
    _end_flag_round(lab_id)             # the lab is gone: its flag round stops being a live lab's round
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
    known = _row(lab_id)
    with placement_context(known["scenario_id"] if known else None):
        _teardown_once_in_context(lab_id)


def _teardown_once_in_context(lab_id: str) -> None:
    row = _row(lab_id)
    if row is None or row["state"] not in {"stopping", "teardown_failed"}:
        return
    _update(lab_id, boot=_BOOT)
    cleanup = _cleanup(row["scenario_id"], row["host_id"], deploy_mode=row["deploy_mode"])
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
