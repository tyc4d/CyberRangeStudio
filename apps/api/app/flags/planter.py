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
E_VERSION_MIX = "deployment_version_mismatch"
E_RECHECK = "recheck_pending"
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
    # The one version this lab was built from: the Scenario IR version and the digest of the generated
    # Compose the caller handed to ``up``. They must be the ones the approval snapshot was taken with.
    ir_version: int | None = None
    compose_source_sha256: str | None = None

    def __repr__(self) -> str:
        return f"LabContext({self.backend}, {self.scenario_id}, lab={self.lab_id}, role={self.role})"


# ----------------------------------------------------------------------------- fixed guest commands
# Every command below is fixed text. The flag is not part of any of them: it is the command's stdin.

_FILE_WRITE = (
    'set -eu; umask 077; d={d}; f="$d"/{b}; u=$(id -u); '
    # The service user the approved placement names, and nobody else, runs this.
    'if [ "$u" != "$1" ]; then exit 26; fi; '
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
    'if [ "$u" != "$1" ]; then exit 26; fi; '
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
        uid = str(int(placement["uid"]))
        return ["sh", "-c", _FILE_WRITE, "cr-flag", uid], flag, ["sh", "-c", _FILE_READ, "cr-flag", uid]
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
        code = result.get("exitcode", result.get("returncode", 1))
        well_formed = isinstance(code, int) and not isinstance(code, bool)
        return {"returncode": code if well_formed else 1,
                "stdout": str(result.get("stdout", "")), "stderr": str(result.get("stderr", "")),
                "truncated": bool(result.get("truncated")),
                # Did the command end by itself, as the transport saw it? The Proxmox fence says so explicitly
                # (the same verdict that keeps or lifts its block); elsewhere: a plain exit, no signal.
                "finished": well_formed and not result.get("signalled") and result.get("finished", True) is True}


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
            compose_sha256=context.compose_sha256, lab_host_id=context.lab_host_id,
            ir_version=approved_placement.get("ir_version"),
            compose_source_sha256=approved_placement.get("compose_source_sha256"))
        if round_row["key_id"] is None:
            round_row = rounds.ensure_key(round_row["round_id"])
    except keys.KeyUnavailable:
        return _unrecorded(context, approved_placement, "failed", E_KEY)
    except Exception as exc:
        log.warning("flag round for %r could not be opened: %s", context, type(exc).__name__)
        return _unrecorded(context, approved_placement, "unknown", E_RECORD)
    round_id = round_row["round_id"]

    operation = secrets.token_hex(8)

    def finish(state: str, code: str | None = None, container: str | None = None) -> dict[str, Any]:
        try:
            # Only this operation's own result is recorded: when something newer (a reset, another plant)
            # took the round over in the meantime, the older result is dropped, never written over it.
            return rounds.set_state(round_id, state, error_code=code, container_id=container,
                                    expect_operation=operation)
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
    def refuse(state: str, code: str) -> dict[str, Any]:
        rounds.mark_void(context.lab_id, operation)           # refused: whatever was proven before no longer counts
        rounds.set_state(round_id, state, error_code=code, operation_id=operation)
        return rounds.view(rounds.get(round_id))

    if pinned != given:
        return refuse("failed", E_CONTEXT)
    try:
        stored = json.loads(round_row["placement_json"])
        placement = (profiles.validate_placement(approved_placement["plan"], stored)
                     if approved_placement.get("plan") is not None else profiles.validate_profile(stored))
        if context.services is not None and placement["host"] not in context.services:
            return refuse("unsupported", E_NOT_DEPLOYED)
        flag = rounds.flag_for_planting(round_id)
        write, stdin, read = guest_commands(placement, flag)
    except (profiles.PlacementError, ValueError, TypeError, KeyError):
        return refuse("unsupported", E_PROFILE)
    except keys.KeyUnavailable:
        return refuse("failed", E_KEY)

    try:
        # Before the lab is touched: any earlier verification is void, durably, also across a crash of this
        # process or a failed write below. If this cannot be written, nothing is started.
        rounds.mark_void(context.lab_id, operation)
        claimed = rounds.set_state(round_id, "planting", operation_id=operation, count_attempt=True)
        if not claimed or not claimed.get("applied"):
            return _current(round_id, round_row)
    except Exception:
        return _current(round_id, round_row, E_RECORD)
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
            if not written["finished"]:
                # A signal, or a reply that contradicts itself: the write may be half done or still going.
                return finish("unknown", E_INTERRUPTED)
            if written["returncode"] != 0:
                return finish("failed", E_WRITE)
            # A new command, so a database answers from committed state and not from this client's session.
            back = session.run(service, read, READ_TIMEOUT)
            if back["returncode"] in _KILLED_BY_TIMEOUT:
                return finish("unknown", E_TIMEOUT)
            if not back["finished"]:
                return finish("unknown", E_INTERRUPTED)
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


def _current(round_id: str, fallback: dict[str, Any], code: str | None = None) -> dict[str, Any]:
    """The round as it stands, for a plant that did not start. Never ``planted`` on the strength of this call."""
    try:
        seen = rounds.view(rounds.get(round_id))
    except Exception:
        seen = None
    seen = seen or rounds.view(fallback) or {}
    if code is not None or seen.get("state") == "planted":
        return {**seen, "state": "unknown", "placement_verified": False, "error_code": code or E_RECORD}
    return seen


def _unrecorded(context: LabContext, approved: dict[str, Any], state: str, code: str) -> dict[str, Any]:
    return {"round_id": None, "scenario_id": context.scenario_id, "owner_kind": context.owner_kind,
            "owner_id": context.owner_id, "lab_id": context.lab_id, "objective_id": approved.get("objective_id"),
            "state": state, "placement_verified": False, "acquisition_verified": None, "error_code": code}


# ----------------------------------------------------------------------------- what is approved

def prepare(scenario_id: str, ir: Any = None) -> dict[str, Any] | None:
    """The flag contract of a scenario as it stands approved NOW, or None when no flag is to be planted.

    None only when the scenario has no exercise or its exercise uses a flag the instructor chose (typed or
    marker). An exercise that uses the planted flag always gets an answer: "ready" with the placement, or
    "unsupported" with a reason code, also when its plan carries no flag contract at all.
    "ready" needs all of: the topology approval that also gates deployment, and the server-kept record
    that an instructor session approved exactly this placement, these connections and this scenario
    version. The answer names that version (``ir_version``); ``deployment_snapshot`` binds it to a Compose.
    """
    from app import store, store_auth
    from app.planner.approval import topology_approval_state
    from app.planner.topology import connections_digest

    ir = store.get(scenario_id) if ir is None else ir
    plan = ir.get("environment_plan") if isinstance(ir, dict) else None
    exercise = store_auth.get_exercise(scenario_id)
    if exercise is None or exercise["flag_source"] != store_auth.PLANTED:
        return None
    version = ir.get("ir_version") if isinstance(ir, dict) else None
    if not profiles.has_placement_contract(plan):
        return {"plan": plan, "objective_id": exercise.get("objective_id"),
                "objective_kind": exercise.get("objective_kind"), "placement_digest": None,
                "exercise_revision": exercise["revision"], "placement": None, "ir_version": version,
                "compose_source_sha256": None, "state": "unsupported", "error_code": E_NOT_APPROVED}
    objective = profiles.scoring_objective(plan)
    digest = profiles.placement_digest(plan)
    base = {"plan": plan, "objective_id": objective["id"] if objective else exercise.get("objective_id"),
            "objective_kind": (objective or {}).get("student_brief") or (objective or {}).get("kind"),
            "placement_digest": digest, "exercise_revision": exercise["revision"], "placement": None,
            "ir_version": version, "compose_source_sha256": None}
    if (not topology_approval_state(ir)["deployable"] or not store_auth.flag_approval_matches(
            scenario_id, placement_digest=digest, connections_digest=connections_digest(plan),
            ir_version=version)):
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


class SnapshotChanged(Exception):
    """The scenario changed while its deployment inputs were being read."""


def deployment_snapshot(scenario_id: str, read_compose: Callable[[], str]
                        ) -> tuple[str, dict[str, Any] | None, Any]:
    """(Compose to deploy, flag approval, the scenario itself) taken from ONE version of the scenario.

    Whatever else the caller derives for this deployment (the ports a kali-lab publishes, for one) must come
    from the returned scenario, not from a later read.

    ``read_compose`` is the caller's own, fully checked way to get the generated Compose (it verifies that
    the Compose is what the current plan generates). The scenario is read before and after it; only when
    both reads are the same version does the pair count. So the Compose that goes to ``up``, the plan the
    placement was validated against and the approval all belong to one (ir_version, placement digest,
    Compose digest). A scenario that keeps changing raises SnapshotChanged: nothing is deployed from a mix.
    """
    from app import store

    for _ in range(3):
        before = store.get(scenario_id)
        compose = read_compose()
        after = store.get(scenario_id)
        if before == after:
            approved = prepare(scenario_id, after)
            if approved is not None:
                approved = {**approved, "compose_source_sha256": hashlib.sha256(compose.encode("utf-8")).hexdigest()}
            return compose, approved, after
    raise SnapshotChanged(scenario_id)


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
        if (approved.get("compose_source_sha256") is None or approved.get("ir_version") is None
                or lab_context.compose_source_sha256 != approved["compose_source_sha256"]
                or lab_context.ir_version != approved["ir_version"]):
            # The lab was built from another Compose or another scenario version than the approval covers.
            return _record_unsupported(lab_context, approved, E_VERSION_MIX)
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
        retry_refusal = row["state"] == "unsupported" and row["error_code"] == E_ISOLATION
        if not row["placement_json"] or (row["state"] == "unsupported" and not retry_refusal):
            return rounds.view(row)
        context = LabContext(
            backend=row["backend"], scenario_id=row["scenario_id"], lab_id=lab_id, owner_kind=row["owner_kind"],
            owner_id=row["owner_id"], deploy_mode=row["deploy_mode"], role=row["role"], transport=transport,
            vmid=vmid if isinstance(vmid, int) and not isinstance(vmid, bool) else row["vmid"],
            host_id=row["host_id"], generation_id=generation_id if isinstance(generation_id, str) else row["generation_id"],
            nonce_sha256=row["nonce_sha256"], compose_sha256=row["compose_sha256"], services=None,
            lab_host_id=row["lab_host_id"], ir_version=row["ir_version"],
            compose_source_sha256=row["compose_source_sha256"])
        return plant_and_verify(context, {
            "ir_version": row["ir_version"], "compose_source_sha256": row["compose_source_sha256"],
            "plan": None, "objective_id": row["objective_id"], "objective_kind": row["objective_kind"],
            "placement": json.loads(row["placement_json"]), "placement_digest": row["placement_digest"],
            "exercise_revision": row["exercise_revision"]})
    except Exception as exc:
        log.warning("flag replanting for lab %s failed before it started: %s", lab_id, type(exc).__name__)
        return {"round_id": None, "lab_id": lab_id, "state": "unknown", "placement_verified": False,
                "acquisition_verified": None, "error_code": E_RECORD}


def invalidate(lab_id: str | None, code: str = E_RESET) -> None:
    """The lab is about to be rolled back, restarted or checked again: its flag is no longer known to be there.

    First the void is written durably (``rounds.mark_void``: a marker beside the database). If that fails
    this raises and the caller must not touch the lab. Then the round's row is updated; if THAT fails, the
    lab is already non-scoring, now and after a restart, until a plant writes ``planted`` for it again."""
    if not lab_id:
        return
    token = secrets.token_hex(8)
    # The marker carries this void's own token, so a plant that started earlier can neither remove it nor,
    # once the row below is updated, record its result.
    rounds.mark_void(lab_id, token)
    try:
        row = rounds.for_lab_raw(lab_id)
        if row is not None and row["ended_at"] is None:
            rounds.set_state(row["round_id"], "unknown" if row["state"] in {"planted", "planting", "unknown"}
                             else row["state"], error_code=code if row["state"] in {"planted", "planting", "unknown"}
                             else row["error_code"], operation_id=token)
    except Exception as exc:
        log.warning("flag round of lab %s is void (durably) but its row was not updated: %s", lab_id,
                    type(exc).__name__)


def _not_recorded(context: LabContext) -> dict[str, Any]:
    return {"round_id": None, "scenario_id": context.scenario_id, "lab_id": context.lab_id, "state": "unknown",
            "placement_verified": False, "acquisition_verified": None, "error_code": E_RECORD}


def _record_unsupported(context: LabContext, approved: dict[str, Any], code: str) -> dict[str, Any]:
    row = rounds.open_round(
        scenario_id=context.scenario_id, owner_kind=context.owner_kind, owner_id=context.owner_id,
        lab_id=context.lab_id, objective_id=approved["objective_id"], objective_kind=approved.get("objective_kind"),
        placement=approved.get("placement") if code == E_ISOLATION else None,
        placement_digest=approved["placement_digest"],
        exercise_revision=approved["exercise_revision"], deploy_mode=context.deploy_mode, backend=context.backend,
        role=context.role, vmid=context.vmid, host_id=context.host_id, generation_id=context.generation_id,
        nonce_sha256=context.nonce_sha256, compose_sha256=context.compose_sha256, lab_host_id=context.lab_host_id,
        ir_version=approved.get("ir_version"), compose_source_sha256=approved.get("compose_source_sha256"),
        needs_key=False)
    return rounds.set_state(row["round_id"], "unsupported", error_code=code)


def summary(result: dict[str, Any] | None) -> dict[str, Any] | None:
    """The part of a plant result that may go into deployment records, lab records and API responses."""
    if result is None:
        return None
    return {key: result.get(key) for key in ("round_id", "objective_id", "state", "placement_verified",
                                             "acquisition_verified", "error_code")}
