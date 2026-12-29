"""Flag rounds: the runtime state of automatic flag planting. Never written into the Scenario IR.

One round per lab. A new lab (first deploy, stop/start, redeploy) opens a new round and supersedes
the owner's earlier ones; a snapshot reset of the same worker keeps its round and plants again.
A round is ``planted`` only after an exact read-back; scoring accepts nothing else.

Rows live in the auth database (same lock as submissions) and hold no flag value: the flag is
derived on demand from the round's key id and its server-owned identity.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from app import store_auth
from app.flags import keys

STATES = ("planned", "planting", "planted", "failed", "unsupported", "unknown")
_BOOT = secrets.token_hex(8)


def _void_marker(lab_id: str) -> Path:
    # Beside the auth database, one small file per lab; the name is a digest, so any lab id is a safe name.
    return Path(store_auth._DB).parent / "flag-void" / hashlib.sha256(lab_id.encode()).hexdigest()


_MARKER_GUARD = threading.Lock()


@contextlib.contextmanager
def _marker_lock():
    """One lock for every read-modify-write of a void marker: this process's threads and, through a lock
    file, other API processes. Writing a newer void and deleting an older one can never interleave."""
    directory = Path(store_auth._DB).parent / "flag-void"
    created = not directory.exists()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if created:
        _fsync_directory(directory.parent)        # the new directory's own entry is durable as well
    with _MARKER_GUARD:
        descriptor = os.open(directory / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield directory
        finally:
            os.close(descriptor)                  # closing releases the lock


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def mark_void(lab_id: str, token: str) -> None:
    """Durably declare the lab's read-back void, independent of the database. Raises OSError when even this
    cannot be written: then the caller must not go on.

    The marker is written BEFORE anything is done to the lab and before the round's row is changed, so a
    database error or an API restart afterwards finds the lab already non-scoring. It holds the token of
    the operation that declared the void; a later void replaces the token. Only the operation whose token
    the marker holds can remove it (``_clear_void``): the newest void always wins, whatever the order in
    which calls finish."""
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{8,64}", token):
        raise ValueError("a void needs the token of the operation that declares it")
    with _marker_lock() as directory:
        marker = _void_marker(lab_id)
        temporary = directory / f".{marker.name}.{secrets.token_hex(8)}"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(descriptor, token.encode())
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.replace(temporary, marker)             # the whole token or the old one, never half of it
        _fsync_directory(directory)


def is_void(lab_id: str) -> bool:
    """True while the lab's read-back is declared void. If that cannot be read, it counts as void."""
    try:
        return _void_marker(lab_id).exists()
    except OSError:
        return True


def _clear_void(lab_id: str, token: str | None) -> bool:
    """Remove the lab's void marker if, and only if, it still holds this operation's token.

    Compare and delete happen under the marker lock. A void that was declared after this operation
    started carries another token and stays. True when no marker is left."""
    with _marker_lock() as directory:
        marker = _void_marker(lab_id)
        try:
            held = marker.read_text()
        except FileNotFoundError:
            return True
        if token is None or not secrets.compare_digest(held, token):
            return False
        marker.unlink()
        _fsync_directory(directory)
        return True


def _drop_void(lab_id: str) -> None:
    """The round is ended and can never score again: its marker is not needed any more."""
    try:
        with _marker_lock() as directory:
            _void_marker(lab_id).unlink(missing_ok=True)
            _fsync_directory(directory)
    except OSError:
        pass                                      # a leftover marker only keeps an ended round non-scoring


def _effective_state(row: sqlite3.Row | dict[str, Any]) -> str:
    """A write that an earlier API process started and never finished has an unknown result, and so has a
    round whose read-back was declared void (whatever its row still says)."""
    if row["state"] == "planting" and row["boot"] != _BOOT:
        return "unknown"
    if row["state"] == "planted" and is_void(row["lab_id"]):
        return "unknown"
    return row["state"]


def view(row: sqlite3.Row | dict[str, Any] | None) -> dict[str, Any] | None:
    """What may leave this module: state and identifiers. No key, no flag, no guest output."""
    if row is None:
        return None
    state = _effective_state(row)
    return {"round_id": row["round_id"], "scenario_id": row["scenario_id"], "owner_kind": row["owner_kind"],
            "owner_id": row["owner_id"], "lab_id": row["lab_id"], "objective_id": row["objective_id"],
            "state": state, "placement_verified": bool(row["placement_verified"]) and state == "planted",
            # None = the acquisition path (reaching the flag from the student's side) was not tested.
            "acquisition_verified": None if row["acquisition_verified"] is None else bool(row["acquisition_verified"]),
            "error_code": row["error_code"], "deploy_mode": row["deploy_mode"],
            "reset_supported": row["deploy_mode"] != "kali-lab" and row["backend"] == "proxmox",
            "placement_digest": row["placement_digest"],
            "plant_count": row["plant_count"], "created_at": row["created_at"], "updated_at": row["updated_at"],
            "verified_at": row["verified_at"], "superseded": row["superseded_at"] is not None,
            "ended": row["ended_at"] is not None}


def _connection():
    return store_auth._conn()


def open_round(*, scenario_id: str, owner_kind: str, owner_id: int | None, lab_id: str, objective_id: str | None,
               objective_kind: str | None, placement: dict[str, Any] | None, placement_digest: str | None,
               exercise_revision: int | None, deploy_mode: str, backend: str, role: str, vmid: int | None,
               host_id: str | None, generation_id: str | None, nonce_sha256: str | None,
               compose_sha256: str | None, lab_host_id: str | None, ir_version: int | None = None,
               compose_source_sha256: str | None = None, needs_key: bool = True) -> dict[str, Any]:
    """The round of this lab: the existing one (same lab, e.g. after a reset) or a new one.

    A new round records what the lab was deployed with: the approved placement itself, its digest, the
    Compose digest and the digest of the lab nonce. Later plants of the same lab use this record, not the
    editable plan. Opening a new round supersedes the owner's earlier rounds of the scenario; their rows
    and submissions stay as history. Raises keys.KeyUnavailable when a key is needed and cannot be had.
    """
    now = time.time()
    with store_auth._LOCK, _connection() as c:
        row = c.execute("SELECT * FROM flag_rounds WHERE lab_id=?", (lab_id,)).fetchone()
        if row is not None:
            if (row["scenario_id"], row["owner_kind"], row["owner_id"]) != (scenario_id, owner_kind, owner_id):
                raise ValueError("the lab already has a flag round of another owner")
            return dict(row)
        key_id = None
        if needs_key:
            first = c.execute("SELECT 1 FROM flag_rounds WHERE key_id IS NOT NULL LIMIT 1").fetchone() is None
            key_id, _ = keys.active_key(may_create=first)
        c.execute("UPDATE flag_rounds SET superseded_at=? WHERE scenario_id=? AND owner_kind=? AND owner_id IS ? "
                  "AND superseded_at IS NULL", (now, scenario_id, owner_kind, owner_id))
        round_id = secrets.token_hex(16)
        c.execute(
            "INSERT INTO flag_rounds(round_id,scenario_id,owner_kind,owner_id,lab_id,objective_id,objective_kind,"
            "placement_json,placement_digest,key_id,exercise_revision,deploy_mode,backend,role,vmid,host_id,"
            "generation_id,nonce_sha256,compose_sha256,lab_host_id,ir_version,compose_source_sha256,state,boot,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'planned',?,?,?)",
            (round_id, scenario_id, owner_kind, owner_id, lab_id, objective_id, objective_kind,
             json.dumps(placement, sort_keys=True) if placement is not None else None, placement_digest, key_id,
             exercise_revision, deploy_mode, backend, role, vmid, host_id, generation_id, nonce_sha256,
             compose_sha256, lab_host_id, ir_version, compose_source_sha256, _BOOT, now, now))
        return dict(c.execute("SELECT * FROM flag_rounds WHERE round_id=?", (round_id,)).fetchone())


def ensure_key(round_id: str) -> dict[str, Any]:
    """Give a round that was first recorded without a key (nothing could be planted then) its key."""
    with store_auth._LOCK, _connection() as c:
        row = c.execute("SELECT * FROM flag_rounds WHERE round_id=?", (round_id,)).fetchone()
        if row["key_id"] is None:
            first = c.execute("SELECT 1 FROM flag_rounds WHERE key_id IS NOT NULL LIMIT 1").fetchone() is None
            c.execute("UPDATE flag_rounds SET key_id=? WHERE round_id=?",
                      (keys.active_key(may_create=first)[0], round_id))
            row = c.execute("SELECT * FROM flag_rounds WHERE round_id=?", (round_id,)).fetchone()
        return dict(row)


def set_state(round_id: str, state: str, *, error_code: str | None = None, operation_id: str | None = None,
              count_attempt: bool = False, container_id: str | None = None,
              expect_operation: str | None = None) -> dict[str, Any]:
    """Record a state. ``planted`` is only ever set by the planter after an exact read-back; every other
    state clears the verification, so a stale ``planted`` can never survive a restart of the lab.

    ``operation_id`` claims the round for a new operation. ``expect_operation`` records a result only if
    that operation still holds the round: an older operation's late result changes nothing. The returned
    view says whether this call changed the row (``applied``). The lab's void marker is removed only by a
    ``planted`` that was applied; a call that changed nothing never opens scoring."""
    if state not in STATES:
        raise ValueError(f"unknown flag state {state!r}")
    now = time.time()
    verified = state == "planted"
    with store_auth._LOCK, _connection() as c:
        applied = c.execute(
            "UPDATE flag_rounds SET state=?, placement_verified=?, verified_at=?, error_code=?, "
            "operation_id=COALESCE(?, operation_id), boot=?, plant_count=plant_count+?, updated_at=?, "
            "container_id=? WHERE round_id=? AND (? IS NULL OR operation_id IS ?) AND ended_at IS NULL",
            (state, int(verified), now if verified else None, error_code, operation_id, _BOOT,
             int(count_attempt), now, container_id if verified else None, round_id,
             expect_operation, expect_operation)).rowcount == 1
        row = c.execute("SELECT * FROM flag_rounds WHERE round_id=?", (round_id,)).fetchone()
    if applied and verified and expect_operation is not None:
        # This very call wrote "planted" for the operation that holds the round. The marker goes only if
        # it is still this operation's own: a void declared meanwhile (its row update may have failed, so
        # the row above could still be written) keeps the lab non-scoring.
        _clear_void(row["lab_id"], expect_operation)
    result = view(row)
    return None if result is None else {**result, "applied": applied}


def end_lab(lab_id: str) -> None:
    """The lab is gone. A write whose result was never learned stays unknown; nothing becomes planted."""
    now = time.time()
    with store_auth._LOCK, _connection() as c:
        c.execute("UPDATE flag_rounds SET ended_at=?, updated_at=?, "
                  "state=CASE WHEN state='planting' THEN 'unknown' ELSE state END, "
                  "placement_verified=CASE WHEN state='planted' THEN placement_verified ELSE 0 END "
                  "WHERE lab_id=? AND ended_at IS NULL", (now, now, lab_id))
        ended = c.execute("SELECT 1 FROM flag_rounds WHERE lab_id=? AND ended_at IS NOT NULL", (lab_id,)).fetchone()
    if ended is not None:
        _drop_void(lab_id)


def end_instance(vmid: int, generation_id: str | None) -> list[dict[str, Any]]:
    """The VM instance (VMID AND reservation generation) is gone: end every round that was planted in it.

    Returns those rounds (lab id, owner), also the ones that were ended before, so that a caller that was
    interrupted can finish closing what belongs to them. A newer VM at the same VMID has another
    generation and is never matched."""
    if not generation_id:
        return []
    with store_auth._LOCK, _connection() as c:
        rows = [dict(row) for row in c.execute(
            "SELECT lab_id, owner_kind, owner_id, scenario_id, ended_at FROM flag_rounds "
            "WHERE vmid=? AND generation_id=?", (vmid, generation_id)).fetchall()]
    for row in rows:
        if row["ended_at"] is None:
            end_lab(row["lab_id"])
    return rows


def open_instance_rounds(vmid: int, generation_id: str | None) -> list[str]:
    """Lab ids of the rounds of this VM instance that are not ended. Read fresh from the database."""
    if not generation_id:
        return []
    with store_auth._LOCK, _connection() as c:
        return [row["lab_id"] for row in c.execute(
            "SELECT lab_id FROM flag_rounds WHERE vmid=? AND generation_id=? AND ended_at IS NULL",
            (vmid, generation_id)).fetchall()]


def get(round_id: str) -> dict[str, Any] | None:
    with store_auth._LOCK, _connection() as c:
        row = c.execute("SELECT * FROM flag_rounds WHERE round_id=?", (round_id,)).fetchone()
    return dict(row) if row else None


def for_lab_raw(lab_id: str) -> dict[str, Any] | None:
    """The lab's round with its recorded deployment pins, for the planter."""
    with store_auth._LOCK, _connection() as c:
        row = c.execute("SELECT * FROM flag_rounds WHERE lab_id=?", (lab_id,)).fetchone()
    return None if row is None else {**dict(row), "state": _effective_state(row)}


def for_lab(lab_id: str) -> dict[str, Any] | None:
    with store_auth._LOCK, _connection() as c:
        return view(c.execute("SELECT * FROM flag_rounds WHERE lab_id=?", (lab_id,)).fetchone())


def current_round(c: sqlite3.Connection, scenario_id: str, student_id: int) -> dict[str, Any] | None:
    """The student's own newest round of the scenario, live or ended (caller holds the auth lock).

    This is the round whose attempts and solved state are shown. Whether a flag may be SUBMITTED for it
    is a separate question: see ``eligibility``.
    """
    row = c.execute("SELECT * FROM flag_rounds WHERE scenario_id=? AND owner_kind='student' AND owner_id=? "
                    "AND superseded_at IS NULL ORDER BY created_at DESC LIMIT 1", (scenario_id, student_id)).fetchone()
    return None if row is None else {**dict(row), "state": _effective_state(row)}


def live_lab_id(student_id: int) -> str | None:
    """The lab id of the student's lab that is ready right now, from the lab service's own records."""
    from app import provisioning
    return provisioning.ready_lab_id(student_id)


def eligibility(row: dict[str, Any] | None, student_id: int, exercise_revision: int) -> str:
    """"planted" when a flag may be submitted for this round right now, otherwise the state to show.

    A round scores only while it is the student's current round, planted under the exercise's current
    revision, verified by read-back, not ended, and the lab it belongs to is the student's ready lab.
    A lab that was stopped or torn down no longer scores, also before a new round exists.
    """
    if row is None or row["exercise_revision"] != exercise_revision or row["ended_at"] is not None:
        return "planned"
    if row["state"] != "planted" or not row["placement_verified"]:
        return row["state"] if row["state"] != "planted" else "unknown"
    if is_void(row["lab_id"]):
        return "unknown"                  # declared void (durably); no score until "planted" is written again
    return "planted" if live_lab_id(student_id) == row["lab_id"] else "planned"


def student_state(scenario_id: str, student_id: int, exercise_revision: int) -> str:
    with store_auth._LOCK, _connection() as c:
        row = current_round(c, scenario_id, student_id)
    return eligibility(row, student_id, exercise_revision)


def student_objective_kind(scenario_id: str, student_id: int) -> str | None:
    """The objective kind of the student's own live round, if any."""
    with store_auth._LOCK, _connection() as c:
        row = current_round(c, scenario_id, student_id)
    return row["objective_kind"] if row and row["ended_at"] is None else None


def _flag_of(row: dict[str, Any]) -> str:
    if not row.get("key_id") or not row.get("objective_id"):
        raise keys.KeyUnavailable("this flag round has no key")
    return keys.derive_flag(keys.key(row["key_id"]), key_id=row["key_id"], scenario_id=row["scenario_id"],
                            owner_kind=row["owner_kind"], owner_id=row["owner_id"], round_id=row["round_id"],
                            objective_id=row["objective_id"])


def flag_for_planting(round_id: str) -> str:
    """The flag of a round, for the planter only."""
    row = get(round_id)
    if row is None:
        raise keys.KeyUnavailable("unknown flag round")
    return _flag_of(row)


def scoring_flag(c: sqlite3.Connection, scenario_id: str, student_id: int, exercise_revision: int) -> tuple[str, str]:
    """(round id, expected flag) of the caller's own current round of a live lab, or FlagNotReady.

    The round is chosen from server records by the authenticated student id alone. Another student's
    round, an older round, an ended round and an instructor round never score.
    """
    row = current_round(c, scenario_id, student_id)
    state = eligibility(row, student_id, exercise_revision)
    if state != "planted":
        raise store_auth.FlagNotReady(state)
    try:
        return row["round_id"], _flag_of(row)
    except keys.KeyUnavailable:
        raise store_auth.FlagNotReady("unknown") from None


def scenario_rounds(scenario_id: str, *, include_superseded: bool = False) -> list[dict[str, Any]]:
    """Rounds of a scenario for the instructor view, newest first."""
    q = "SELECT * FROM flag_rounds WHERE scenario_id=?" + ("" if include_superseded else " AND superseded_at IS NULL")
    with store_auth._LOCK, _connection() as c:
        rows = c.execute(q + " ORDER BY created_at DESC", (scenario_id,)).fetchall()
    return [{**view(row), "placement": json.loads(row["placement_json"]) if row["placement_json"] else None}
            for row in rows]


def reveal(round_id: str, *, actor_id: int) -> str | None:
    """The flag of a planted round, for an instructor. Audited without the value; None when not revealable."""
    row = get(round_id)
    flag = None
    # Only the flag of a lab that is live now and belongs to the exercise as it is now: not an ended round,
    # not one a newer round replaced, not one planted before the flag source was changed.
    exercise = store_auth.get_exercise(row["scenario_id"]) if row is not None else None
    if (row is not None and _effective_state(row) == "planted" and row["placement_verified"]
            and not is_void(row["lab_id"])
            and row["ended_at"] is None and row["superseded_at"] is None and exercise is not None
            and exercise["flag_source"] == store_auth.PLANTED and exercise["revision"] == row["exercise_revision"]):
        try:
            flag = _flag_of(row)
        except keys.KeyUnavailable:
            flag = None
    with store_auth._LOCK, _connection() as c:
        c.execute("INSERT INTO flag_audit(action,actor_id,scenario_id,round_id,subject_id,result,ts) "
                  "VALUES('reveal',?,?,?,?,?,?)",
                  (actor_id, row["scenario_id"] if row else None, round_id, row["owner_id"] if row else None,
                   "revealed" if flag else "refused", time.time()))
    return flag


def audit(action: str, *, actor_id: int, result: str, scenario_id: str | None = None, round_id: str | None = None,
          subject_id: int | None = None, detail: str | None = None) -> None:
    """One line of the operator audit trail. Identifiers and outcomes only; never a flag, never guest text."""
    from app.flags.scrub import scrub_text
    with store_auth._LOCK, _connection() as c:
        c.execute("INSERT INTO flag_audit(action,actor_id,scenario_id,round_id,subject_id,result,ts,detail) "
                  "VALUES(?,?,?,?,?,?,?,?)", (action, actor_id, scenario_id, round_id, subject_id, result, time.time(),
                                              scrub_text(detail)[:200] if detail else None))


def audit_log(scenario_id: str | None = None) -> list[dict[str, Any]]:
    with store_auth._LOCK, _connection() as c:
        rows = c.execute("SELECT * FROM flag_audit" + (" WHERE scenario_id=?" if scenario_id else "") + " ORDER BY id",
                         (scenario_id,) if scenario_id else ()).fetchall()
    return [dict(row) for row in rows]
