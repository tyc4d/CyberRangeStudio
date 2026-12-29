"""Flag rounds: the runtime state of automatic flag planting. Never written into the Scenario IR.

One round per lab. A new lab (first deploy, stop/start, redeploy) opens a new round and supersedes
the owner's earlier ones; a snapshot reset of the same worker keeps its round and plants again.
A round is ``planted`` only after an exact read-back; scoring accepts nothing else.

Rows live in the auth database (same lock as submissions) and hold no flag value: the flag is
derived on demand from the round's key id and its server-owned identity.
"""
from __future__ import annotations

import secrets
import sqlite3
import time
from typing import Any

from app import store_auth
from app.flags import keys

STATES = ("planned", "planting", "planted", "failed", "unsupported", "unknown")
_BOOT = secrets.token_hex(8)


def _effective_state(row: sqlite3.Row | dict[str, Any]) -> str:
    """A write that an earlier API process started and never finished has an unknown result."""
    if row["state"] == "planting" and row["boot"] != _BOOT:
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
            "plant_count": row["plant_count"], "created_at": row["created_at"], "updated_at": row["updated_at"],
            "verified_at": row["verified_at"], "superseded": row["superseded_at"] is not None,
            "ended": row["ended_at"] is not None}


def _connection():
    return store_auth._conn()


def open_round(*, scenario_id: str, owner_kind: str, owner_id: int | None, lab_id: str, objective_id: str | None,
               placement_digest: str | None, exercise_revision: int | None, deploy_mode: str, backend: str,
               role: str, vmid: int | None, host_id: str | None, generation_id: str | None,
               needs_key: bool = True) -> dict[str, Any]:
    """The round of this lab: the existing one (same lab, e.g. after a reset) or a new one.

    Opening a new round supersedes the owner's earlier rounds of the scenario. Their rows and
    submissions stay as history. Raises keys.KeyUnavailable when a key is needed and cannot be had.
    """
    now = time.time()
    with store_auth._LOCK, _connection() as c:
        row = c.execute("SELECT * FROM flag_rounds WHERE lab_id=?", (lab_id,)).fetchone()
        if row is not None:
            if (row["scenario_id"], row["owner_kind"], row["owner_id"]) != (scenario_id, owner_kind, owner_id):
                raise ValueError("the lab already has a flag round of another owner")
            if needs_key and row["key_id"] is None:          # first recorded as unsupported, plantable now
                first = c.execute("SELECT 1 FROM flag_rounds WHERE key_id IS NOT NULL LIMIT 1").fetchone() is None
                c.execute("UPDATE flag_rounds SET key_id=?, objective_id=?, placement_digest=?, exercise_revision=? "
                          "WHERE round_id=?", (keys.active_key(may_create=first)[0], objective_id, placement_digest,
                                               exercise_revision, row["round_id"]))
                row = c.execute("SELECT * FROM flag_rounds WHERE lab_id=?", (lab_id,)).fetchone()
            return dict(row)
        key_id = None
        if needs_key:
            first = c.execute("SELECT 1 FROM flag_rounds WHERE key_id IS NOT NULL LIMIT 1").fetchone() is None
            key_id, _ = keys.active_key(may_create=first)
        c.execute("UPDATE flag_rounds SET superseded_at=? WHERE scenario_id=? AND owner_kind=? AND owner_id IS ? "
                  "AND superseded_at IS NULL", (now, scenario_id, owner_kind, owner_id))
        round_id = secrets.token_hex(16)
        c.execute(
            "INSERT INTO flag_rounds(round_id,scenario_id,owner_kind,owner_id,lab_id,objective_id,placement_digest,"
            "key_id,exercise_revision,deploy_mode,backend,role,vmid,host_id,generation_id,state,boot,created_at,"
            "updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'planned',?,?,?)",
            (round_id, scenario_id, owner_kind, owner_id, lab_id, objective_id, placement_digest, key_id,
             exercise_revision, deploy_mode, backend, role, vmid, host_id, generation_id, _BOOT, now, now))
        return dict(c.execute("SELECT * FROM flag_rounds WHERE round_id=?", (round_id,)).fetchone())


def set_state(round_id: str, state: str, *, error_code: str | None = None, operation_id: str | None = None,
              count_attempt: bool = False) -> dict[str, Any]:
    """Record a state. ``planted`` is only ever set by the planter after an exact read-back; every other
    state clears the verification, so a stale ``planted`` can never survive a restart of the lab."""
    if state not in STATES:
        raise ValueError(f"unknown flag state {state!r}")
    now = time.time()
    verified = state == "planted"
    with store_auth._LOCK, _connection() as c:
        c.execute("UPDATE flag_rounds SET state=?, placement_verified=?, verified_at=?, error_code=?, "
                  "operation_id=COALESCE(?, operation_id), boot=?, plant_count=plant_count+?, updated_at=? "
                  "WHERE round_id=?",
                  (state, int(verified), now if verified else None, error_code, operation_id, _BOOT,
                   int(count_attempt), now, round_id))
        return view(c.execute("SELECT * FROM flag_rounds WHERE round_id=?", (round_id,)).fetchone())


def end_lab(lab_id: str) -> None:
    """The lab is gone. A write whose result was never learned stays unknown; nothing becomes planted."""
    now = time.time()
    with store_auth._LOCK, _connection() as c:
        c.execute("UPDATE flag_rounds SET ended_at=?, updated_at=?, "
                  "state=CASE WHEN state='planting' THEN 'unknown' ELSE state END, "
                  "placement_verified=CASE WHEN state='planted' THEN placement_verified ELSE 0 END "
                  "WHERE lab_id=? AND ended_at IS NULL", (now, now, lab_id))


def get(round_id: str) -> dict[str, Any] | None:
    with store_auth._LOCK, _connection() as c:
        row = c.execute("SELECT * FROM flag_rounds WHERE round_id=?", (round_id,)).fetchone()
    return dict(row) if row else None


def for_lab(lab_id: str) -> dict[str, Any] | None:
    with store_auth._LOCK, _connection() as c:
        return view(c.execute("SELECT * FROM flag_rounds WHERE lab_id=?", (lab_id,)).fetchone())


def current_round(c: sqlite3.Connection, scenario_id: str, student_id: int) -> dict[str, Any] | None:
    """The student's own newest round of the scenario (caller holds the auth lock)."""
    row = c.execute("SELECT * FROM flag_rounds WHERE scenario_id=? AND owner_kind='student' AND owner_id=? "
                    "AND superseded_at IS NULL ORDER BY created_at DESC LIMIT 1", (scenario_id, student_id)).fetchone()
    return None if row is None else {**dict(row), "state": _effective_state(row)}


def student_state(scenario_id: str, student_id: int) -> str:
    with store_auth._LOCK, _connection() as c:
        row = current_round(c, scenario_id, student_id)
    return row["state"] if row else "planned"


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
    """(round id, expected flag) of the caller's own current round, or FlagNotReady.

    Only a round that is planted, verified by read-back and planted under the exercise's current
    revision scores. Another student's round, an older round and an instructor round never do:
    the round is chosen from server records by the authenticated student id alone.
    """
    row = current_round(c, scenario_id, student_id)
    if row is None:
        raise store_auth.FlagNotReady("planned")
    if row["state"] != "planted" or not row["placement_verified"]:
        raise store_auth.FlagNotReady(row["state"])
    if row["exercise_revision"] != exercise_revision:
        raise store_auth.FlagNotReady("planned")
    try:
        return row["round_id"], _flag_of(row)
    except keys.KeyUnavailable:
        raise store_auth.FlagNotReady("unknown") from None


def scenario_rounds(scenario_id: str, *, include_superseded: bool = False) -> list[dict[str, Any]]:
    """Rounds of a scenario for the instructor view, newest first."""
    q = "SELECT * FROM flag_rounds WHERE scenario_id=?" + ("" if include_superseded else " AND superseded_at IS NULL")
    with store_auth._LOCK, _connection() as c:
        rows = c.execute(q + " ORDER BY created_at DESC", (scenario_id,)).fetchall()
    return [view(row) for row in rows]


def reveal(round_id: str, *, actor_id: int) -> str | None:
    """The flag of a planted round, for an instructor. Audited without the value; None when not revealable."""
    row = get(round_id)
    flag = None
    if row is not None and _effective_state(row) == "planted" and row["placement_verified"]:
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


def audit_log(scenario_id: str | None = None) -> list[dict[str, Any]]:
    with store_auth._LOCK, _connection() as c:
        rows = c.execute("SELECT * FROM flag_audit" + (" WHERE scenario_id=?" if scenario_id else "") + " ORDER BY id",
                         (scenario_id,) if scenario_id else ()).fetchall()
    return [dict(row) for row in rows]
