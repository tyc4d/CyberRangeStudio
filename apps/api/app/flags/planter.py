"""Plant one flag in one lab and prove it by reading it back.

``plant_and_verify(lab_context, approved_placement)`` is the only code that writes a flag. The
instructor deploy path (``manager``) and the student lab path (``provisioning``) both call it
through ``plant_lab``, each with an explicit ``LabContext`` taken from the ``up`` they just ran:
the target is never looked up from "the scenario's latest deployment".

Write and read-back run in ONE fenced guest session. On Proxmox that session holds the
placement lock and has re-proven the active reservation, its generation, ownership, (for a
kali-lab) the lab nonce and the Target role, and isolation, so a stop, reset or redeploy cannot
slip in between. Nothing here changes a mount, a port, a privilege or ``read_only``.

The result is state only. The flag, the guest commands and the guest output never leave this
module: not in the return value, not in an exception, not in a log line.
"""
from __future__ import annotations

import logging
import secrets
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Iterator

from app.flags import keys, profiles, rounds
from app.planner.synthetic_data import FLAG_COLUMN, FLAG_ROW_KEY

log = logging.getLogger(__name__)

WRITE_TIMEOUT = 60
READ_TIMEOUT = 30
MAX_READBACK = 256
_LOCAL_LOCKS: dict[str, threading.Lock] = {}
_LOCAL_LOCKS_GUARD = threading.Lock()

# What a refused or failed plant is called. Codes only: no guest text is ever stored.
E_NOT_APPROVED = "placement_not_approved"
E_NO_PLACEMENT = "no_supported_placement"
E_VM_HOST = "vm_host_unsupported"
E_PROFILE = "placement_rejected"
E_KEY = "key_unavailable"
E_CONTEXT = "lab_context_rejected"
E_WRITE = "write_failed"
E_READ = "readback_failed"
E_MISMATCH = "readback_mismatch"
E_TIMEOUT = "result_unknown_timeout"
E_INTERRUPTED = "result_unknown_interrupted"
E_RECORD = "state_not_recorded"


@dataclass(frozen=True)
class LabContext:
    """Exactly which lab a flag goes into. Every field comes from server records of this ``up``."""
    backend: str                       # "proxmox" | "local-docker"
    scenario_id: str
    lab_id: str                        # one per lab instance; a snapshot reset keeps it
    owner_kind: str                    # "student" | "instructor"
    owner_id: int | None               # the authenticated student id; None for an instructor deployment
    deploy_mode: str                   # "analysis" | "training" | "kali-lab"
    role: str                          # "worker" | "target" (kali-lab: the Target VM, never Kali)
    transport: Any                     # ProxmoxBackend, or None for local Docker
    vmid: int | None = None
    host_id: str | None = None         # the reservation host id of that VM
    generation_id: str | None = None   # the reservation generation of that VM
    lab_host_id: str | None = None     # kali-lab: the lab's host id
    lab_nonce: str | None = None       # kali-lab: the lab nonce

    def __repr__(self) -> str:         # never print the nonce
        return f"LabContext({self.backend}, {self.scenario_id}, lab={self.lab_id}, role={self.role})"


# ----------------------------------------------------------------------------- fixed guest commands
# The only variable in any command is the flag, and it is checked against FLAG_RE first, so it is
# safe as an argv element and as a quoted SQL literal. Identifiers come from the whitelist above.

_FILE_WRITE = (
    'set -eu; umask 022; d={d}; f="$d"/{b}; '
    'if [ -L "$d" ]; then exit 21; fi; '
    'mkdir -p "$d"; if [ ! -d "$d" ] || [ -L "$d" ]; then exit 21; fi; '
    'if [ -L "$f" ] || [ -d "$f" ]; then exit 22; fi; '
    't="$d"/.{b}.$$; rm -f "$t"; printf \'%s\\n\' "$1" > "$t"; chmod {m} "$t"; mv -f "$t" "$f"'
).format(d=profiles.FLAG_DIRECTORY, b=profiles.FLAG_BASENAME, m=profiles.FLAG_FILE_MODE)
_FILE_READ = (
    'set -eu; f={d}/{b}; '
    'if [ -L {d} ] || [ -L "$f" ] || [ ! -f "$f" ]; then exit 22; fi; '
    'if [ "$(wc -c < "$f")" -gt 64 ]; then exit 23; fi; '
    'if [ "$(stat -c %a "$f")" != "{m3}" ]; then exit 24; fi; '
    'cat "$f"'
).format(d=profiles.FLAG_DIRECTORY, b=profiles.FLAG_BASENAME, m3=profiles.FLAG_FILE_MODE.lstrip("0"))

# The planted row per synthetic table: a fixed key, visibly an exercise record, never a usable account.
_ROW_COLUMNS = {
    "customer_records": ("id, full_name, {column}", "{key}, 'Exercise record', '{flag}'"),
    "app_accounts": ("id, username, display_name, account_role, {column}",
                     "{key}, 'exercise-record', 'Exercise record', 'none', '{flag}'"),
}
_MYSQL_CLIENT = {
    "mysql": 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql --protocol=socket -uroot --batch --skip-column-names app -e "$1"',
    "mariadb": 'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb --protocol=socket -uroot --batch '
               '--skip-column-names app -e "$1"',
}


def _sql(table: str, flag: str) -> tuple[str, str]:
    columns, values = _ROW_COLUMNS[table]
    write = (f"BEGIN; DELETE FROM {table} WHERE id = {FLAG_ROW_KEY}; "
             f"INSERT INTO {table} ({columns.format(column=FLAG_COLUMN)}) "
             f"VALUES ({values.format(key=FLAG_ROW_KEY, flag=flag)}); COMMIT;")
    return write, f"SELECT {FLAG_COLUMN} FROM {table} WHERE id = {FLAG_ROW_KEY};"


def guest_commands(placement: dict[str, Any], flag: str) -> tuple[list[str], list[str]]:
    """(write argv, read-back argv) to run inside the placement's container. Fixed text plus the flag."""
    if not keys.FLAG_RE.fullmatch(flag):
        raise profiles.PlacementError("refusing to plant a value that is not a platform flag")
    profile = profiles.PROFILES[placement["profile"]]
    if profile["kind"] == "file":
        return (["sh", "-c", _FILE_WRITE, "cr-flag", flag], ["sh", "-c", _FILE_READ, "cr-flag"])
    table = placement["table"]
    if table not in _ROW_COLUMNS or table not in profiles.SYNTHETIC_TABLES:
        raise profiles.PlacementError("the flag placement names a table that is not synthetic")
    write, read = _sql(table, flag)
    if profile["engine"] == "postgres":
        client = ["psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", profile["database"]]
        return [*client, "-c", write], [*client, "-c", read]
    client = ["sh", "-c", _MYSQL_CLIENT[profile["engine"]], "cr-flag"]
    return [*client, write], [*client, read]


# ----------------------------------------------------------------------------- fenced sessions

class ContextRejected(Exception):
    """The lab could not be proven to be the one in the context. Nothing was written."""


@contextmanager
def _session(context: LabContext) -> Iterator[Callable[[str, list[str], int], dict[str, Any]]]:
    """Yield ``run(service_id, argv, timeout) -> {"returncode", "stdout", "stderr"}`` for one fenced operation."""
    if context.backend == "proxmox":
        if (not isinstance(context.vmid, int) or isinstance(context.vmid, bool) or not context.host_id
                or not context.generation_id or context.role not in {"worker", "target"}):
            raise ContextRejected("incomplete lab context")
        kali = context.deploy_mode == "kali-lab"
        if kali != (context.role == "target") or (kali and not (context.lab_host_id and context.lab_nonce)):
            raise ContextRejected("lab role does not fit the deploy mode")
        try:
            fence = context.transport.fenced_guest_session(
                context.scenario_id, vmid=context.vmid, host_id=context.host_id,
                generation_id=context.generation_id,
                **({"lab_host_id": context.lab_host_id, "lab_nonce": context.lab_nonce} if kali else {}))
            run = fence.__enter__()
        except Exception as exc:
            raise ContextRejected(type(exc).__name__) from None
        try:
            def call(service_id: str, argv: list[str], timeout: int) -> dict[str, Any]:
                result = run(service_id, argv, timeout)
                return {"returncode": int(result.get("exitcode", result.get("returncode", 1))),
                        "stdout": str(result.get("stdout", "")), "stderr": str(result.get("stderr", ""))}
            yield call
        finally:
            fence.__exit__(None, None, None)
        return
    if context.backend == "local-docker":
        # Non-attack QA only. exec_in_service keeps refusing deliberately vulnerable images (D6).
        from app.deploy.backends import local_docker
        with _LOCAL_LOCKS_GUARD:
            lock = _LOCAL_LOCKS.setdefault(context.scenario_id, threading.Lock())
        with lock:
            yield lambda service_id, argv, timeout: local_docker.exec_in_service(
                context.scenario_id, service_id, argv, timeout)
        return
    raise ContextRejected("unsupported backend")


def _is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, TimeoutError) or "timeout" in str(exc).casefold()


# ----------------------------------------------------------------------------- the one entry point

def plant_and_verify(lab_context: LabContext, approved_placement: dict[str, Any]) -> dict[str, Any]:
    """Plant this lab round's flag at the approved placement and read it back, in one fenced operation.

    ``approved_placement`` is what ``approved_placement()`` returned: the plan it belongs to, its
    scoring objective, the digest the approval is bound to and the exercise revision. Returns the
    round's sanitised view. ``state`` is ``planted`` only when the value read back, by a fresh
    command after the write committed, equals the flag exactly; a timeout or an interruption after
    the write started is ``unknown``, never ``failed`` and never ``planted``. Never raises.
    """
    context = lab_context
    try:
        round_row = rounds.open_round(
            scenario_id=context.scenario_id, owner_kind=context.owner_kind, owner_id=context.owner_id,
            lab_id=context.lab_id, objective_id=approved_placement["objective_id"],
            placement_digest=approved_placement["placement_digest"],
            exercise_revision=approved_placement["exercise_revision"], deploy_mode=context.deploy_mode,
            backend=context.backend, role=context.role, vmid=context.vmid, host_id=context.host_id,
            generation_id=context.generation_id)
    except keys.KeyUnavailable:
        return _unrecorded(context, approved_placement, "failed", E_KEY)
    except Exception as exc:
        log.warning("flag round for %r could not be opened: %s", context, type(exc).__name__)
        return _unrecorded(context, approved_placement, "unknown", E_RECORD)
    round_id = round_row["round_id"]

    def finish(state: str, code: str | None = None) -> dict[str, Any]:
        try:
            return rounds.set_state(round_id, state, error_code=code)
        except Exception as exc:
            # The guest may hold the flag, but it is not recorded: the round is not planted.
            log.warning("flag state of round %s was not recorded: %s", round_id, type(exc).__name__)
            return {**(rounds.view(round_row) or {}), "state": "unknown", "placement_verified": False,
                    "error_code": E_RECORD}

    # The round this lab already has must be for the same approved placement; a lab is never re-pointed.
    if round_row["placement_digest"] != approved_placement["placement_digest"]:
        return finish("failed", E_PROFILE)
    try:
        placement = profiles.validate_placement(approved_placement["plan"], approved_placement["placement"])
        flag = rounds.flag_for_planting(round_id)
        write, read = guest_commands(placement, flag)
    except profiles.PlacementError:
        return finish("unsupported", E_PROFILE)
    except keys.KeyUnavailable:
        return finish("failed", E_KEY)

    try:
        # Any earlier verification is void from here on, also across a crash of this process.
        rounds.set_state(round_id, "planting", operation_id=secrets.token_hex(8), count_attempt=True)
    except Exception:
        return finish("unknown", E_RECORD)
    wrote = False
    try:
        with _session(context) as run:
            wrote = True
            written = run(placement["host"], write, WRITE_TIMEOUT)
            if written["returncode"] != 0:
                return finish("failed", E_WRITE)
            # A new command, so a database answers from committed state and not from this client's session.
            back = run(placement["host"], read, READ_TIMEOUT)
            if back["returncode"] != 0 or back["stderr"]:
                return finish("failed", E_READ)
            value = back["stdout"]
            if len(value) > MAX_READBACK or not secrets.compare_digest(
                    (value[:-1] if value.endswith("\n") else value).encode(), flag.encode()):
                return finish("failed", E_MISMATCH)
            return finish("planted")
    except ContextRejected:
        return finish("failed", E_CONTEXT)
    except BaseException as exc:
        # After the write was sent the guest may or may not hold the flag.
        outcome = finish("unknown" if wrote else "failed",
                         (E_TIMEOUT if _is_timeout(exc) else E_INTERRUPTED) if wrote else E_CONTEXT)
        if not isinstance(exc, Exception):
            raise
        log.warning("flag planting for %r ended with %s", context, type(exc).__name__)
        return outcome
    finally:
        del flag, write, read


def _unrecorded(context: LabContext, approved: dict[str, Any], state: str, code: str) -> dict[str, Any]:
    return {"round_id": None, "scenario_id": context.scenario_id, "owner_kind": context.owner_kind,
            "owner_id": context.owner_id, "lab_id": context.lab_id, "objective_id": approved.get("objective_id"),
            "state": state, "placement_verified": False, "acquisition_verified": None, "error_code": code}


# ----------------------------------------------------------------------------- what is approved

def approved_placement(scenario_id: str) -> dict[str, Any] | None:
    """The flag contract of a scenario as it stands approved, or None when no flag is to be planted.

    None: no teaching plan with the flag contract, or the exercise uses a flag the instructor chose
    (typed or marker), or there is no exercise. Otherwise a dict with ``state`` "ready" plus the
    placement, or ``state`` "unsupported" with the reason code (no approval, null placement, VM host).
    The same approval verdict gates this as gates deployment; the student path gets no shortcut.
    """
    from app import store, store_auth
    from app.planner.approval import topology_approval_state

    ir = store.get(scenario_id)
    plan = ir.get("environment_plan") if isinstance(ir, dict) else None
    exercise = store_auth.get_exercise(scenario_id)
    if not profiles.has_placement_contract(plan) or exercise is None or exercise["flag_source"] != store_auth.PLANTED:
        return None
    objective = profiles.scoring_objective(plan)
    base = {"plan": plan, "objective_id": objective["id"] if objective else exercise.get("objective_id"),
            "placement_digest": profiles.placement_digest(plan), "exercise_revision": exercise["revision"],
            "placement": None}
    if not topology_approval_state(ir)["deployable"]:
        return {**base, "state": "unsupported", "error_code": E_NOT_APPROVED}
    placement = objective.get("flag_placement") if objective else None
    if placement is None:
        host = next((h for h in plan.get("hosts") or [] if isinstance(h, dict)
                     and objective and h.get("id") == objective.get("target_host")), {})
        vm = host.get("runtime") == "vm"
        return {**base, "state": "unsupported", "error_code": E_VM_HOST if vm else E_NO_PLACEMENT}
    return {**base, "state": "ready", "placement": placement}


def plant_lab(lab_context: LabContext, *, on_start: Callable[[], None] | None = None) -> dict[str, Any] | None:
    """Plant the approved flag of the context's scenario in that lab. None: this scenario plants no flag.

    Used after ``up`` and after a snapshot reset. Never raises and never changes the lab's own outcome:
    a lab can be running with a flag that is failed, unsupported or unknown, and is reported so.
    """
    try:
        approved = approved_placement(lab_context.scenario_id)
        if approved is None:
            return None
        if on_start is not None:
            on_start()                 # a flag is configured: the caller's real "flag" stage starts here
        if approved["state"] != "ready":
            return _record_unsupported(lab_context, approved)
        return plant_and_verify(lab_context, approved)
    except Exception as exc:
        log.warning("flag planting for %r failed before it started: %s", lab_context, type(exc).__name__)
        return {"round_id": None, "scenario_id": lab_context.scenario_id, "lab_id": lab_context.lab_id,
                "state": "unknown", "placement_verified": False, "acquisition_verified": None,
                "error_code": E_RECORD}


def _record_unsupported(context: LabContext, approved: dict[str, Any]) -> dict[str, Any]:
    row = rounds.open_round(
        scenario_id=context.scenario_id, owner_kind=context.owner_kind, owner_id=context.owner_id,
        lab_id=context.lab_id, objective_id=approved["objective_id"], placement_digest=approved["placement_digest"],
        exercise_revision=approved["exercise_revision"], deploy_mode=context.deploy_mode, backend=context.backend,
        role=context.role, vmid=context.vmid, host_id=context.host_id, generation_id=context.generation_id,
        needs_key=False)
    return rounds.set_state(row["round_id"], "unsupported", error_code=approved["error_code"])


def summary(result: dict[str, Any] | None) -> dict[str, Any] | None:
    """The part of a plant result that may go into deployment records, lab records and API responses."""
    if result is None:
        return None
    return {key: result.get(key) for key in ("round_id", "objective_id", "state", "placement_verified",
                                             "acquisition_verified", "error_code")}
