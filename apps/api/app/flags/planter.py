"""Plant one flag in one lab and prove it by reading it back.

``plant_and_verify(lab_context, approved_placement)`` is the only code that writes a flag. The
instructor deploy path (``manager``) and the student lab path (``provisioning``) both reach it:

* ``prepare(scenario_id)`` is called BEFORE ``up``. It fixes what is approved at that moment (the
  placement, its digest, the exercise revision). ``plant_lab(context, approved)`` then plants exactly
  that in exactly the lab that this ``up`` returned. The editable plan is not read again.
* ``replant_lab(...)`` (snapshot reset, re-entry, re-check) uses what the lab's own round recorded at
  its first plant: the same placement, Compose digest and nonce digest. A lab is never re-pointed.

The ``LabContext`` pins the lab: VMID, role, reservation generation, the sha256 of the lab nonce and the
digest of the Compose it runs. On Proxmox the backend's fenced session re-proves all of them before
every single command, under one placement lock, so nothing can run in between and nothing is written to
a lab that is not exactly this one. Nothing here changes a mount, a port, a privilege or ``read_only``.

The flag travels on the command's standard input only: never in an argv, never in an SQL text that a
server could log. The result is state only. The flag and the guest output never leave this module.
"""
from __future__ import annotations

import hashlib
import json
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
_KILLED_BY_TIMEOUT = frozenset({124, 137})        # the guest-side hard stop ended the command
_LOCAL_LOCKS: dict[str, threading.RLock] = {}
_LOCAL_LOCKS_GUARD = threading.Lock()

# What a refused or failed plant is called. Codes only: no guest text is ever stored.
E_NOT_APPROVED = "placement_not_approved"
E_NO_PLACEMENT = "no_supported_placement"
E_VM_HOST = "vm_host_unsupported"
E_PROFILE = "placement_rejected"
E_NOT_DEPLOYED = "placement_not_deployed"
E_ISOLATION = "isolation_unconfirmed"
E_KEY = "key_unavailable"
E_CONTEXT = "lab_context_rejected"
E_CONTAINER = "container_changed"
E_WRITE = "write_failed"
E_READ = "readback_failed"
E_TRUNCATED = "readback_truncated"
E_MISMATCH = "readback_mismatch"
E_TIMEOUT = "result_unknown_timeout"
E_INTERRUPTED = "result_unknown_interrupted"
E_UNRESOLVED = "result_unknown_unresolved"
E_RESET = "reset_not_completed"
E_RECORD = "state_not_recorded"


def nonce_digest(nonce: Any) -> str | None:
    """sha256 of a lab nonce. Callers hash the nonce an ``up`` returned at once and drop the nonce."""
    return hashlib.sha256(nonce.encode()).hexdigest() if isinstance(nonce, str) and nonce else None


@dataclass(frozen=True)
class LabContext:
    """Exactly which lab a flag goes into. Every field comes from server records of this lab's ``up``."""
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
    nonce_sha256: str | None = None    # sha256 of the creation nonce (worker) or lab nonce (kali Target)
    compose_sha256: str | None = None  # digest of the Compose this lab runs, as the backend deployed it
    services: frozenset[str] | None = None   # services of that Compose; None when replanting from the round
    lab_host_id: str | None = None     # kali-lab: the lab's host id

    def __repr__(self) -> str:
        return f"LabContext({self.backend}, {self.scenario_id}, lab={self.lab_id}, role={self.role})"


# ----------------------------------------------------------------------------- fixed guest commands
# Every command below is fixed text. The flag is not part of any of them: it is the command's stdin.

_FILE_WRITE = (
    'set -eu; umask 077; d={d}; f="$d"/{b}; u=$(id -u); '
    'if [ -L "$d" ]; then exit 21; fi; '
    'if [ ! -e "$d" ]; then mkdir -m 0755 "$d" || exit 21; fi; '
    'if [ -L "$d" ] || [ ! -d "$d" ]; then exit 21; fi; '
    # Only a directory this user owns and nobody else can write to: its entries cannot be swapped under us.
    'if [ "$(stat -c %u "$d")" != "$u" ]; then exit 25; fi; '
    'chmod 0755 "$d"; if [ "$(stat -c %a "$d")" != 755 ]; then exit 25; fi; '
    'if [ -d "$f" ] && [ ! -L "$f" ]; then exit 22; fi; '
    # mktemp creates the file exclusively and never follows a link; rename then replaces the name atomically.
    't=$(mktemp "$d"/.flag.XXXXXX); head -c 64 > "$t"; chmod {m} "$t"; '
    'if [ -L "$f" ]; then rm -f -- "$f"; fi; mv -f -- "$t" "$f"'
).format(d=profiles.FLAG_DIRECTORY, b=profiles.FLAG_BASENAME, m=profiles.FLAG_FILE_MODE)
_FILE_READ = (
    'set -eu; d={d}; f="$d"/{b}; u=$(id -u); '
    'if [ -L "$d" ] || [ ! -d "$d" ] || [ -L "$f" ] || [ ! -f "$f" ]; then exit 22; fi; '
    'if [ "$(stat -c %u "$d")" != "$u" ] || [ "$(stat -c %u "$f")" != "$u" ]; then exit 25; fi; '
    'if [ "$(stat -c %a "$d")" != 755 ] || [ "$(stat -c %a "$f")" != {m3} ]; then exit 24; fi; '
    'if [ "$(wc -c < "$f")" -gt 64 ]; then exit 23; fi; '
    'cat -- "$f"'
).format(d=profiles.FLAG_DIRECTORY, b=profiles.FLAG_BASENAME, m3=profiles.FLAG_FILE_MODE.lstrip("0"))

# The planted row per synthetic table: a fixed key, visibly an exercise record, never a usable account.
_ROW_COLUMNS = {
    "customer_records": ("id, full_name, {column}", "{key}, 'Exercise record', '{flag}'"),
    "app_accounts": ("id, username, display_name, account_role, {column}",
                     "{key}, 'exercise-record', 'Exercise record', 'none', '{flag}'"),
}
# The SQL that carries the flag is a script on stdin. Its first statements stop this session from logging
# statements, also failing ones, so the flag cannot reach the database server's log.
_SQL_QUIET = {
    "postgres": "SET log_statement = 'none';\nSET log_min_error_statement = 'panic';\n"
                "SET log_min_duration_statement = -1;\n",
    "mysql": "SET SESSION sql_log_off = 1;\n",
    "mariadb": "SET SESSION sql_log_off = 1;\n",
}
_PSQL = ["psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=terse", "-U", "postgres"]
_MYSQL_CLIENT = {
    "mysql": 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql --protocol=socket -uroot --batch --skip-column-names app',
    "mariadb": 'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb --protocol=socket -uroot --batch '
               '--skip-column-names app',
}


def _sql(table: str, flag: str, engine: str = "postgres") -> tuple[str, str]:
    """(write script for stdin, read-back query). The flag is checked against FLAG_RE before this is called."""
    columns, values = _ROW_COLUMNS[table]
    begin = "BEGIN" if engine == "postgres" else "START TRANSACTION"
    write = (f"{_SQL_QUIET[engine]}{begin};\nDELETE FROM {table} WHERE id = {FLAG_ROW_KEY};\n"
             f"INSERT INTO {table} ({columns.format(column=FLAG_COLUMN)}) "
             f"VALUES ({values.format(key=FLAG_ROW_KEY, flag=flag)});\nCOMMIT;\n")
    return write, f"SELECT {FLAG_COLUMN} FROM {table} WHERE id = {FLAG_ROW_KEY};"


def guest_commands(placement: dict[str, Any], flag: str) -> tuple[list[str], str, list[str]]:
    """(write argv, write stdin, read-back argv) for the placement's container.

    Neither argv contains the flag. The stdin is the flag itself (file) or the fixed SQL script with the
    flag as a quoted literal (safe: the flag must match FLAG_RE; identifiers come from the whitelist).
    """
    if not keys.FLAG_RE.fullmatch(flag):
        raise profiles.PlacementError("refusing to plant a value that is not a platform flag")
    profile = profiles.PROFILES[placement["profile"]]
    if profile["kind"] == "file":
        return ["sh", "-c", _FILE_WRITE], flag, ["sh", "-c", _FILE_READ]
    table = placement["table"]
    if table not in _ROW_COLUMNS or table not in profiles.SYNTHETIC_TABLES:
        raise profiles.PlacementError("the flag placement names a table that is not synthetic")
    engine = profile["engine"]
    write, read = _sql(table, flag, engine)
    if engine == "postgres":
        client = [*_PSQL, "-d", profile["database"]]
        return [*client, "-f", "-"], write, [*client, "-c", read]
    client = ["sh", "-c", _MYSQL_CLIENT[engine]]
    return client, write, ["sh", "-c", _MYSQL_CLIENT[engine] + ' -e "$1"', "cr-flag", read]


# ----------------------------------------------------------------------------- fenced sessions

class ContextRejected(Exception):
    """The lab could not be proven to be the one in the context. Nothing was written."""


class Unresolved(Exception):
    """An earlier flag command may still be running in this lab. Nothing was written."""


def local_lock(scenario_id: str) -> threading.RLock:
    """One lock per local scenario, shared by planting and by the local teardown."""
    with _LOCAL_LOCKS_GUARD:
        return _LOCAL_LOCKS.setdefault(scenario_id, threading.RLock())


class _Session:
    def __init__(self, run: Callable[..., dict[str, Any]], container_id: Callable[[str], str | None]):
        self._run, self.container_id = run, container_id

    def run(self, service_id: str, argv: list[str], timeout: int, input_data: str | None = None) -> dict[str, Any]:
        result = self._run(service_id, argv, timeout, input_data)
        return {"returncode": int(result.get("exitcode", result.get("returncode", 1))),
                "stdout": str(result.get("stdout", "")), "stderr": str(result.get("stderr", "")),
                "truncated": bool(result.get("truncated")) or bool(result.get("signalled"))}


@contextmanager
def _session(context: LabContext) -> Iterator[_Session]:
    if context.backend == "proxmox":
        kali = context.deploy_mode == "kali-lab"
        if (not isinstance(context.vmid, int) or isinstance(context.vmid, bool) or not context.host_id
                or not context.generation_id or context.role not in {"worker", "target"}
                or not context.nonce_sha256 or not context.compose_sha256
                or kali != (context.role == "target") or kali != bool(context.lab_host_id)):
            raise ContextRejected("incomplete lab context")
        try:
            fence = context.transport.fenced_guest_session(
                context.scenario_id, vmid=context.vmid, host_id=context.host_id,
                generation_id=context.generation_id, role=context.role, nonce_sha256=context.nonce_sha256,
                compose_sha256=context.compose_sha256, **({"lab_host_id": context.lab_host_id} if kali else {}))
            guest = fence.__enter__()
        except Exception as exc:
            if type(exc).__name__ == "FlagOperationUnresolved":
                raise Unresolved() from None
            raise ContextRejected(type(exc).__name__) from None
        try:
            yield _Session(lambda service, argv, timeout, data: guest.run(service, argv, timeout, input_data=data),
                           guest.container_id)
        finally:
            fence.__exit__(None, None, None)
        return
    if context.backend == "local-docker":
        # Non-attack QA only. exec_in_service keeps refusing deliberately vulnerable images (D6).
        from app.deploy.backends import local_docker

        def container_id(service_id: str) -> str | None:
            listed = local_docker._compose_command(context.scenario_id, "ps", ["-q", service_id], timeout=20)
            ids = str(listed.get("stdout", "")).split()
            return ids[0] if listed.get("returncode") == 0 and len(ids) == 1 else None

        with local_lock(context.scenario_id):
            yield _Session(lambda service, argv, timeout, data: local_docker.exec_in_service(
                context.scenario_id, service, argv, timeout, input_text=data), container_id)
        return
    raise ContextRejected("unsupported backend")


def _is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, TimeoutError) or "timeout" in str(exc).casefold()


# ----------------------------------------------------------------------------- the one entry point

def plant_and_verify(lab_context: LabContext, approved_placement: dict[str, Any]) -> dict[str, Any]:
    """Plant this lab round's flag at the approved placement and read it back, in one fenced operation.

    ``approved_placement`` is what ``prepare()`` returned before this lab's ``up`` (or, for a lab that
    already has a round, what that round recorded). Returns the round's sanitised view. ``state`` is
    ``planted`` only when a second, separate command returned exactly the flag, completely (not
    truncated), from the same container the write went to. A timeout or an interruption after the write
    was sent is ``unknown``, never ``failed`` and never ``planted``. Never raises.
    """
    context = lab_context
    try:
        round_row = rounds.open_round(
            scenario_id=context.scenario_id, owner_kind=context.owner_kind, owner_id=context.owner_id,
            lab_id=context.lab_id, objective_id=approved_placement["objective_id"],
            objective_kind=approved_placement.get("objective_kind"),
            placement=approved_placement["placement"], placement_digest=approved_placement["placement_digest"],
            exercise_revision=approved_placement["exercise_revision"], deploy_mode=context.deploy_mode,
            backend=context.backend, role=context.role, vmid=context.vmid, host_id=context.host_id,
            generation_id=context.generation_id, nonce_sha256=context.nonce_sha256,
            compose_sha256=context.compose_sha256, lab_host_id=context.lab_host_id)
    except keys.KeyUnavailable:
        return _unrecorded(context, approved_placement, "failed", E_KEY)
    except Exception as exc:
        log.warning("flag round for %r could not be opened: %s", context, type(exc).__name__)
        return _unrecorded(context, approved_placement, "unknown", E_RECORD)
    round_id = round_row["round_id"]

    def finish(state: str, code: str | None = None, container: str | None = None) -> dict[str, Any]:
        try:
            return rounds.set_state(round_id, state, error_code=code, container_id=container)
        except Exception as exc:
            # The guest may hold the flag, but it is not recorded: the round is not planted.
            log.warning("flag state of round %s was not recorded: %s", round_id, type(exc).__name__)
            return {**(rounds.view(round_row) or {}), "state": "unknown", "placement_verified": False,
                    "error_code": E_RECORD}

    # The lab's own round is the authority: same VM, generation, nonce, Compose and placement as at its
    # first plant. A lab is never re-pointed, whatever the editable plan says now.
    pinned = {key: round_row[key] for key in ("vmid", "generation_id", "nonce_sha256", "compose_sha256",
                                              "placement_digest", "role", "host_id", "backend")}
    given = {"vmid": context.vmid, "generation_id": context.generation_id, "nonce_sha256": context.nonce_sha256,
             "compose_sha256": context.compose_sha256, "placement_digest": approved_placement["placement_digest"],
             "role": context.role, "host_id": context.host_id, "backend": context.backend}
    if pinned != given:
        return finish("failed", E_CONTEXT)
    try:
        stored = json.loads(round_row["placement_json"])
        placement = (profiles.validate_placement(approved_placement["plan"], stored)
                     if approved_placement.get("plan") is not None else profiles.validate_profile(stored))
        if context.services is not None and placement["host"] not in context.services:
            return finish("unsupported", E_NOT_DEPLOYED)
        flag = rounds.flag_for_planting(round_id)
        write, stdin, read = guest_commands(placement, flag)
    except (profiles.PlacementError, ValueError, TypeError):
        return finish("unsupported", E_PROFILE)
    except keys.KeyUnavailable:
        return finish("failed", E_KEY)

    try:
        # Any earlier verification is void from here on, also across a crash of this process.
        rounds.set_state(round_id, "planting", operation_id=secrets.token_hex(8), count_attempt=True)
    except Exception:
        return finish("unknown", E_RECORD)
    sent = False
    try:
        with _session(context) as session:
            service = placement["host"]
            container = session.container_id(service)
            if not container:
                return finish("failed", E_CONTAINER)
            sent = True
            written = session.run(service, write, WRITE_TIMEOUT, stdin)
            if written["returncode"] in _KILLED_BY_TIMEOUT:
                return finish("unknown", E_TIMEOUT)
            if written["returncode"] != 0:
                return finish("failed", E_WRITE)
            # A new command, so a database answers from committed state and not from this client's session.
            back = session.run(service, read, READ_TIMEOUT)
            if back["returncode"] in _KILLED_BY_TIMEOUT:
                return finish("unknown", E_TIMEOUT)
            if back["returncode"] != 0 or back["stderr"]:
                return finish("failed", E_READ)
            if back["truncated"]:
                return finish("failed", E_TRUNCATED)
            value = back["stdout"]
            if len(value) > MAX_READBACK or not secrets.compare_digest(
                    (value[:-1] if value.endswith("\n") else value).encode(), flag.encode()):
                return finish("failed", E_MISMATCH)
            if session.container_id(service) != container:       # the container was replaced meanwhile
                return finish("failed", E_CONTAINER)
            return finish("planted", container=container)
    except ContextRejected:
        return finish("failed", E_CONTEXT)
    except Unresolved:
        return finish("unknown", E_UNRESOLVED)
    except BaseException as exc:
        # After the write was sent the guest may or may not hold the flag.
        outcome = finish("unknown" if sent else "failed",
                         (E_TIMEOUT if _is_timeout(exc) else E_INTERRUPTED) if sent else E_CONTEXT)
        if not isinstance(exc, Exception):
            raise
        log.warning("flag planting for %r ended with %s", context, type(exc).__name__)
        return outcome
    finally:
        del flag, write, stdin, read


def _unrecorded(context: LabContext, approved: dict[str, Any], state: str, code: str) -> dict[str, Any]:
    return {"round_id": None, "scenario_id": context.scenario_id, "owner_kind": context.owner_kind,
            "owner_id": context.owner_id, "lab_id": context.lab_id, "objective_id": approved.get("objective_id"),
            "state": state, "placement_verified": False, "acquisition_verified": None, "error_code": code}


# ----------------------------------------------------------------------------- what is approved

def prepare(scenario_id: str) -> dict[str, Any] | None:
    """The flag contract of a scenario as it stands approved NOW, or None when no flag is to be planted.

    Call it before ``up`` and hand the result to ``plant_lab`` after it: the lab gets what was approved
    when it was deployed, not what the plan says later.

    None: no teaching plan with the flag contract, or the exercise uses a flag the instructor chose (typed
    or marker), or there is no exercise. Otherwise ``state`` is "ready" with the placement, or
    "unsupported" with a reason code. "ready" needs all of: the topology approval that also gates
    deployment, and the server-kept record that an instructor session approved exactly this placement,
    these connections and this scenario version. An approval object inside the IR is not enough.
    """
    from app import store, store_auth
    from app.planner.approval import topology_approval_state
    from app.planner.topology import connections_digest

    ir = store.get(scenario_id)
    plan = ir.get("environment_plan") if isinstance(ir, dict) else None
    exercise = store_auth.get_exercise(scenario_id)
    if not profiles.has_placement_contract(plan) or exercise is None or exercise["flag_source"] != store_auth.PLANTED:
        return None
    objective = profiles.scoring_objective(plan)
    digest = profiles.placement_digest(plan)
    base = {"plan": plan, "objective_id": objective["id"] if objective else exercise.get("objective_id"),
            "objective_kind": (objective or {}).get("student_brief") or (objective or {}).get("kind"),
            "placement_digest": digest, "exercise_revision": exercise["revision"], "placement": None}
    if (not topology_approval_state(ir)["deployable"] or not store_auth.flag_approval_matches(
            scenario_id, placement_digest=digest, connections_digest=connections_digest(plan),
            ir_version=ir.get("ir_version"))):
        return {**base, "state": "unsupported", "error_code": E_NOT_APPROVED}
    placement = objective.get("flag_placement") if objective else None
    if placement is None:
        host = next((h for h in plan.get("hosts") or [] if isinstance(h, dict)
                     and objective and h.get("id") == objective.get("target_host")), {})
        vm = host.get("runtime") == "vm"
        return {**base, "state": "unsupported", "error_code": E_VM_HOST if vm else E_NO_PLACEMENT}
    try:
        profiles.validate_placement(plan, placement)
    except profiles.PlacementError:
        return {**base, "state": "unsupported", "error_code": E_PROFILE}
    return {**base, "state": "ready", "placement": placement}


approved_placement = prepare


def plant_lab(lab_context: LabContext, approved: dict[str, Any] | None, *,
              on_start: Callable[[], None] | None = None,
              refuse: str | None = None) -> dict[str, Any] | None:
    """Plant what ``prepare()`` returned before this lab's ``up``. None: this scenario plants no flag.

    ``refuse`` is a reason code for not planting although a placement is approved (for example local
    isolation that was not confirmed); it is recorded as ``unsupported``. Never raises and never changes
    the lab's own outcome: a lab can run with a flag that is failed, unsupported or unknown.
    """
    try:
        if approved is None:
            return None
        if on_start is not None:
            on_start()                 # a flag is configured: the caller's real "flag" stage starts here
        if approved["state"] != "ready" or refuse:
            return _record_unsupported(lab_context, approved, refuse or approved["error_code"])
        return plant_and_verify(lab_context, approved)
    except Exception as exc:
        log.warning("flag planting for %r failed before it started: %s", lab_context, type(exc).__name__)
        return _not_recorded(lab_context)


def replant_lab(lab_id: str, *, transport: Any, vmid: Any = None, generation_id: Any = None,
                on_start: Callable[[], None] | None = None) -> dict[str, Any] | None:
    """Plant again in a lab that already has a round (snapshot reset, re-entry, re-check).

    Everything comes from that round: placement, Compose digest, nonce digest, role. The caller adds only
    the VM it believes the lab runs on; a different VMID or generation than the round recorded is refused.
    None when the lab has no round or its exercise no longer uses the planted flag.
    """
    try:
        from app import store_auth
        row = rounds.for_lab_raw(lab_id)
        if row is None or row["ended_at"] is not None:
            return None
        exercise = store_auth.get_exercise(row["scenario_id"])
        if exercise is None or exercise["flag_source"] != store_auth.PLANTED:
            return None
        if on_start is not None:
            on_start()
        if not row["placement_json"] or row["state"] == "unsupported":
            return rounds.view(row)
        context = LabContext(
            backend=row["backend"], scenario_id=row["scenario_id"], lab_id=lab_id, owner_kind=row["owner_kind"],
            owner_id=row["owner_id"], deploy_mode=row["deploy_mode"], role=row["role"], transport=transport,
            vmid=vmid if isinstance(vmid, int) and not isinstance(vmid, bool) else row["vmid"],
            host_id=row["host_id"], generation_id=generation_id if isinstance(generation_id, str) else row["generation_id"],
            nonce_sha256=row["nonce_sha256"], compose_sha256=row["compose_sha256"], services=None,
            lab_host_id=row["lab_host_id"])
        return plant_and_verify(context, {
            "plan": None, "objective_id": row["objective_id"], "objective_kind": row["objective_kind"],
            "placement": json.loads(row["placement_json"]), "placement_digest": row["placement_digest"],
            "exercise_revision": row["exercise_revision"]})
    except Exception as exc:
        log.warning("flag replanting for lab %s failed before it started: %s", lab_id, type(exc).__name__)
        return {"round_id": None, "lab_id": lab_id, "state": "unknown", "placement_verified": False,
                "acquisition_verified": None, "error_code": E_RECORD}


def invalidate(lab_id: str | None, code: str = E_RESET) -> None:
    """The lab is about to be rolled back or restarted: its flag is no longer known to be there."""
    if not lab_id:
        return
    try:
        row = rounds.for_lab_raw(lab_id)
        if row is not None and row["ended_at"] is None and row["state"] in {"planted", "planting"}:
            rounds.set_state(row["round_id"], "unknown", error_code=code)
    except Exception as exc:
        log.warning("flag round of lab %s could not be invalidated: %s", lab_id, type(exc).__name__)
        raise


def _not_recorded(context: LabContext) -> dict[str, Any]:
    return {"round_id": None, "scenario_id": context.scenario_id, "lab_id": context.lab_id, "state": "unknown",
            "placement_verified": False, "acquisition_verified": None, "error_code": E_RECORD}


def _record_unsupported(context: LabContext, approved: dict[str, Any], code: str) -> dict[str, Any]:
    row = rounds.open_round(
        scenario_id=context.scenario_id, owner_kind=context.owner_kind, owner_id=context.owner_id,
        lab_id=context.lab_id, objective_id=approved["objective_id"], objective_kind=approved.get("objective_kind"),
        placement=None, placement_digest=approved["placement_digest"],
        exercise_revision=approved["exercise_revision"], deploy_mode=context.deploy_mode, backend=context.backend,
        role=context.role, vmid=context.vmid, host_id=context.host_id, generation_id=context.generation_id,
        nonce_sha256=context.nonce_sha256, compose_sha256=context.compose_sha256, lab_host_id=context.lab_host_id,
        needs_key=False)
    return rounds.set_state(row["round_id"], "unsupported", error_code=code)


def summary(result: dict[str, Any] | None) -> dict[str, Any] | None:
    """The part of a plant result that may go into deployment records, lab records and API responses."""
    if result is None:
        return None
    return {key: result.get(key) for key in ("round_id", "objective_id", "state", "placement_verified",
                                             "acquisition_verified", "error_code")}
