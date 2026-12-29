"""Exercise catalog, assignment and flag scoring (student-platform Phase 5).

Instructors (/api/instructor/...): mark a scenario as an exercise and set its flag (a typed value, or the
scenario's real exploit marker so scoring matches validation truth), assign exercises to students and read
progress. Students (/api/student/flag): submit a flag for their own assigned exercise.
Flag values are never returned by any endpoint, with one exception: an instructor may reveal the planted
flag of one lab round (role-gated, never cached, audited without the value).

An exercise with ``flag_source: planted`` has no flag of its own: the platform plants a different flag in
every lab round and scores each student against their own round. Runtime flag state comes from the round
table, never from the Scenario IR.
"""
from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field

from app import store, store_auth
from app.auth import require_user
from app.flags import profiles, rounds
from app.planner.approval import topology_approval_state
from app.planner.topology import connections_digest

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/instructor", tags=["exercises"])
student_router = APIRouter(prefix="/api/student", tags=["exercises"])


class ExerciseBody(BaseModel):
    title: str | None = None
    difficulty: Literal["easy", "medium", "hard"] | None = None
    description: str | None = None
    # Either a typed flag, or seed it from the scenario's vetted exploit marker. Neither keeps the current flag.
    flag: str | None = None
    seed_from_marker: bool = False
    proof_id: str | None = None
    # The instructor's explicit choice of the automatic flag of the approved plan, instead of a typed one.
    use_planted_flag: bool = False


class AssignExerciseBody(BaseModel):
    student_ids: list[int] = []
    usernames: list[str] = []


class StudentTargetBody(BaseModel):
    """Exactly one target: one student, or explicitly all of them."""
    student_id: int | None = None
    all: bool = False


class RecoverBody(BaseModel):
    # Tear the lab down (the ordinary, ownership-checked teardown) when the command cannot be proven finished.
    destroy: bool = False
    reason: str = Field(default="", max_length=200)


class FlagSubmitBody(BaseModel):
    value: str
    scenario_id: str | None = None


# ---------- exploit marker (validation truth) ----------

def exploit_markers(scenario_id: str) -> list[dict[str, Any]]:
    """The runner-owned, SHA-pinned exploit proofs that apply to this scenario's services, with their expected
    marker and whether a validation run has reached it. Same mapping the PoC runner uses (poc.service)."""
    ir = store.get(scenario_id)
    if not isinstance(ir, dict):
        return []
    from app.poc import service as poc_service
    from app.poc import store as poc_store
    from app.poc.runner import payloads

    try:
        runs = poc_store.get_runs(scenario_id)
        chain = poc_store.get_chain(scenario_id) or {}
    except Exception:
        runs, chain = [], {}
    objective = bool(chain.get("objective_reached"))
    found: dict[str, dict[str, Any]] = {}
    for svc in ir.get("services") or []:
        proof_id = poc_service._proof_for_service(svc)
        if not proof_id or proof_id in found:
            continue
        proof = payloads.KNOWN_POC_PROOFS[proof_id]
        passed = any(isinstance(r, dict) and r.get("status") == "PASS" for r in runs)
        found[proof_id] = {"proof_id": proof_id, "marker": proof["expected_marker"],
                           "validated": passed or objective, "objective_reached": objective}
    return list(found.values())


def _marker_flag(scenario_id: str, proof_id: str | None) -> tuple[str, str]:
    markers = exploit_markers(scenario_id)
    if proof_id:
        markers = [m for m in markers if m["proof_id"] == proof_id]
    if not markers:
        raise HTTPException(status_code=422, detail={"code": "no_marker",
                                                     "message": "this scenario has no vetted exploit marker"})
    return markers[0]["marker"], markers[0]["proof_id"]


# ---------- instructor ----------

def _require_scenario(scenario_id: str) -> None:
    if store.get(scenario_id) is None:
        raise HTTPException(status_code=404, detail="scenario not found")


def _plan_flag(scenario_id: str) -> dict[str, Any] | None:
    """The scoring objective and placement of the scenario's current plan, with whether it is approved."""
    ir = store.get(scenario_id)
    view = profiles.instructor_view(ir.get("environment_plan") if isinstance(ir, dict) else None)
    if view is None:
        return None
    plan = ir["environment_plan"]
    # Approved for the flag = the deployment gate AND the server-kept record of an instructor's approval.
    approved = topology_approval_state(ir)["deployable"] and store_auth.flag_approval_matches(
        scenario_id, placement_digest=profiles.placement_digest(plan),
        connections_digest=connections_digest(plan), ir_version=ir.get("ir_version"))
    return {**view, "approved": approved, "placement_digest": profiles.placement_digest(plan)}


@router.get("/exercises")
def list_exercises(_: dict = Depends(require_user("instructor"))):
    return {"exercises": [{**exercise, "plan_flag": _plan_flag(exercise["scenario_id"])}
                          for exercise in store_auth.list_exercises()]}


@router.get("/exercises/{scenario_id}/flag")
def exercise_flag_state(scenario_id: str, _: dict = Depends(require_user("instructor"))):
    """Where the flag goes (from the plan) and the state of each lab round's flag. No flag value."""
    exercise = store_auth.get_exercise(scenario_id)
    if exercise is None:
        raise HTTPException(status_code=404, detail="exercise not found")
    names = {u["id"]: u["username"] for u in store_auth.list_users("student")}
    plan_flag = _plan_flag(scenario_id)
    current = (plan_flag or {}).get("placement_digest")
    # Each lab keeps the placement it was deployed with. "placement" is that lab's own; "placement_current"
    # says whether it is still what the plan shows now.
    return {"scenario_id": scenario_id, "flag_source": exercise["flag_source"], "plan_flag": plan_flag,
            "rounds": [{**r, "username": names.get(r["owner_id"]),
                        "placement_current": r["placement_digest"] == current}
                       for r in rounds.scenario_rounds(scenario_id)]}


@router.post("/exercises/{scenario_id}/rounds/{round_id}/reveal")
def reveal_round_flag(scenario_id: str, round_id: str, response: Response,
                      user: dict = Depends(require_user("instructor"))):
    """Show an instructor the planted flag of one lab round. The round is chosen from server records; the
    answer is never cached; the audit entry holds who, which round and the result, not the value."""
    response.headers["Cache-Control"] = "no-store"
    row = rounds.get(round_id)
    if row is None or row["scenario_id"] != scenario_id:
        raise HTTPException(status_code=404, detail="flag round not found", headers={"Cache-Control": "no-store"})
    flag = rounds.reveal(round_id, actor_id=user["id"])
    if flag is None:
        raise HTTPException(status_code=409, headers={"Cache-Control": "no-store"},
                            detail={"code": "flag_not_planted", "message": "this round has no verified planted flag"})
    return {"round_id": round_id, "flag": flag}


@router.get("/exercises/{scenario_id}/marker")
def marker_info(scenario_id: str, _: dict = Depends(require_user("instructor"))):
    """Whether a real exploit marker exists to seed the flag from (the marker value is not returned)."""
    _require_scenario(scenario_id)
    return {"markers": [{k: v for k, v in m.items() if k != "marker"} for m in exploit_markers(scenario_id)]}


@router.put("/exercises/{scenario_id}")
def upsert_exercise(scenario_id: str, body: ExerciseBody, _: dict = Depends(require_user("instructor"))):
    _require_scenario(scenario_id)
    if body.seed_from_marker and body.flag:
        raise HTTPException(status_code=422, detail="give either a flag value or seed_from_marker, not both")
    if body.use_planted_flag and (body.flag or body.seed_from_marker):
        raise HTTPException(status_code=422, detail="give either the planted flag or a flag of your own, not both")
    flag, source, proof_id, planted = body.flag, "value", None, None
    if body.seed_from_marker:
        flag, proof_id = _marker_flag(scenario_id, body.proof_id)
        source = "marker"
    if body.use_planted_flag:
        plan_flag = _plan_flag(scenario_id)
        if plan_flag is None or not plan_flag["flag_placement"] or not plan_flag["approved"]:
            raise HTTPException(status_code=422, detail={
                "code": "no_placement", "message": "this scenario has no approved flag placement"})
        planted = {"objective_id": plan_flag["objective_id"], "objective_kind": plan_flag["kind"],
                   "placement_digest": plan_flag["placement_digest"]}
    try:
        return store_auth.upsert_exercise(scenario_id, title=body.title, difficulty=body.difficulty,
                                          description=body.description, flag=flag, flag_source=source,
                                          proof_id=proof_id, planted=planted)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


# ---------- operator recovery (instructor only, audited) ----------

def operator(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    """The instructor behind an operator action. A refused attempt is written to the audit trail as well."""
    from app.auth import bearer_token
    user = store_auth.get_session_user(bearer_token(authorization) or "")
    if user is None or user["role"] != "instructor":
        try:
            rounds.audit("operator_denied", actor_id=user["id"] if user else 0, result="denied")
        except Exception:
            pass                      # a refusal changes nothing; it must not turn into a server error
        if user is None:
            raise HTTPException(status_code=401, detail="not authenticated", headers={"WWW-Authenticate": "Bearer"})
        raise HTTPException(status_code=403, detail="instructor role required")
    return user


def _audit_first(action: str, user: dict[str, Any], detail: str) -> None:
    """Write the intent BEFORE the action. An action that cannot be recorded does not happen."""
    try:
        rounds.audit(action, actor_id=user["id"], result="intent", detail=detail)
    except Exception:
        raise HTTPException(status_code=503, detail={
            "code": "audit_unavailable", "message": "the action was not started: it could not be recorded"})


def _audit_outcome(action: str, user: dict[str, Any], result: str, detail: str, scenario_id: Any = None) -> None:
    try:
        rounds.audit(action, actor_id=user["id"], result=result, detail=detail, scenario_id=scenario_id)
    except Exception:
        log.error("operator action %s ended with %s but its outcome could not be recorded (%s)", action, result, detail)


def _lab_backend() -> Any:
    from app import provisioning
    try:
        return provisioning._backend()
    except Exception:
        raise HTTPException(status_code=503, detail={"code": "backend_unavailable",
                                                     "message": "the lab backend is not available"})


@router.get("/flag-operations")
def unresolved_flag_operations(user: dict = Depends(operator)):
    """Flag commands whose end is not proven. Each one keeps its lab from being reset or removed."""
    keep = ("operation_id", "scenario_id", "host_id", "vmid", "state", "updated_at")
    operations = [{key: operation.get(key) for key in keep}
                  for operation in _lab_backend().unresolved_flag_operations()]
    _audit_outcome("list_flag_operations", user, f"listed:{len(operations)}", "")
    return {"operations": operations}


@router.post("/flag-operations/{operation_id}/recover")
def recover_flag_operation(operation_id: str, body: RecoverBody | None = None, user: dict = Depends(operator)):
    """Release one blocking flag operation, on proof only.

    The backend first tries the proof again. With ``destroy`` it otherwise tears the lab down, but only the
    VM that is provably the operation's own (the reservation generation and creation nonce recorded when the
    operation started), and releases only after that VM is proven absent. The intent is written to the
    audit trail before anything is done; if that fails, nothing is done. After a removal the deployment, the
    student lab and the flag round are closed too."""
    from app import provisioning
    from app.deploy import manager
    body = body or RecoverBody()
    detail = f"operation={operation_id[:64]} destroy={body.destroy} reason={body.reason}"
    backend = _lab_backend()
    _audit_first("recover_flag_operation", user, detail)
    if not provisioning._BACKEND_LOCK.acquire(timeout=provisioning.EXEC_LOCK_WAIT):
        _audit_outcome("recover_flag_operation", user, "refused:lab_busy", detail)
        raise HTTPException(status_code=503, detail={"code": "lab_busy", "message": "the lab service is busy"})
    try:
        try:
            outcome = backend.recover_flag_operation(operation_id, destroy=body.destroy)
        except Exception as exc:
            outcome = {"found": True, "released": False, "reason": f"backend_error:{type(exc).__name__}"}
    finally:
        provisioning._BACKEND_LOCK.release()
    remaining: list[str] = []
    if outcome.get("removed"):
        # The operation's own VM is provably gone. What still has to be closed is not taken from this
        # call's own steps but read from the records, every time: is the operation released, are the flag
        # rounds of that VM instance ended, is the instructor deployment closed, is the student lab closed?
        # Each closing step is idempotent and bound to the instance's reservation generation. So a recovery
        # that was interrupted anywhere (also after a failed release write) is finished by asking again.
        _close_removed_instance(outcome, operation_id)
        remaining = _still_open(outcome)
    result = ("released:" + str(outcome.get("proof"))) if outcome.get("released") else (
        "refused:" + str(outcome.get("reason") or "not_found"))
    if outcome.get("already_released"):
        result = "already_" + result
    if outcome.get("removed"):
        result += ":records_closed" if not remaining else ":still_open=" + ",".join(remaining)
    _audit_outcome("recover_flag_operation", user, result, detail, outcome.get("scenario_id"))
    if not outcome.get("found"):
        raise HTTPException(status_code=404, detail={"code": "no_operation", "message": "no such operation"})
    if remaining:
        # The VM is gone but something still says otherwise. Not a success: the same request finishes it.
        raise HTTPException(status_code=503, detail={
            "code": "recovery_not_finished", "removed": True, "remaining": remaining,
            "message": "the lab was removed but its recovery is not finished; send the request again"})
    if not outcome.get("released"):
        raise HTTPException(status_code=409, detail={"code": "not_released", "reason": outcome.get("reason"),
                                                     "removed": False,
                                                     "message": "the operation was not released"})
    return {"operation_id": operation_id, "released": True, "proof": outcome.get("proof"),
            "removed": bool(outcome.get("removed"))}


def _close_removed_instance(outcome: dict[str, Any], operation_id: str) -> None:
    """Close the rounds, the instructor deployment and the student lab of one removed VM instance. Every
    step runs, whatever the others did; what is left afterwards is judged by ``_still_open``."""
    from app import provisioning
    from app.deploy import manager
    try:
        ended = rounds.end_instance(outcome["vmid"], outcome.get("generation_id"))
    except Exception as exc:
        log.error("recovery of %s: flag rounds not closed: %s", operation_id[:64], type(exc).__name__)
        ended = []
    steps = [lambda: manager.flag_instance_removed(outcome["scenario_id"], vmid=outcome["vmid"],
                                                   host_id=outcome.get("host_id"),
                                                   generation_id=outcome.get("generation_id"))]
    steps += [lambda lab_id=row["lab_id"]: provisioning.instance_removed(lab_id, outcome["vmid"])
              for row in ended if row["owner_kind"] == "student"]
    for step in steps:
        try:
            step()
        except Exception as exc:
            log.error("recovery of %s: a record was not closed: %s", operation_id[:64], type(exc).__name__)


def _still_open(outcome: dict[str, Any]) -> list[str]:
    """What the records still show as open for the removed VM instance, read again now. A part that cannot
    be read counts as open."""
    from app import provisioning
    from app.deploy import manager
    vmid, generation = outcome["vmid"], outcome.get("generation_id")
    remaining = [] if outcome.get("released") else ["operation"]
    try:
        open_rounds = rounds.open_instance_rounds(vmid, generation)
        if open_rounds:
            remaining.append("round")
        with store_auth._LOCK, store_auth._conn() as c:
            labs = [row["lab_id"] for row in c.execute(
                "SELECT lab_id FROM flag_rounds WHERE vmid=? AND generation_id IS ? AND owner_kind='student'",
                (vmid, generation)).fetchall()]
    except Exception:
        remaining.append("round")
        labs = []
    try:
        active = manager._active_proxmox_deployment(outcome["scenario_id"]) if outcome.get("host_id") == "worker" else None
        if active is not None and active.get("vmid") == vmid and active.get("generation_id") == generation:
            remaining.append("deployment")
    except Exception:
        remaining.append("deployment")
    try:
        if any(provisioning.lab_still_holds(lab_id, vmid) for lab_id in labs):
            remaining.append("lab")
    except Exception:
        remaining.append("lab")
    return remaining


@router.post("/labs/{lab_id}/retry-cleanup")
def retry_lab_cleanup(lab_id: str, user: dict = Depends(operator)):
    """Start the teardown of a lab again after its automatic attempts ran out. It is the same verified
    teardown: it still refuses a lab with an unresolved flag operation."""
    from app import provisioning
    detail = f"lab={lab_id[:64]}"
    _audit_first("retry_lab_cleanup", user, detail)
    outcome = provisioning.retry_cleanup(lab_id)
    _audit_outcome("retry_lab_cleanup", user, "retried" if outcome["retried"] else "refused",
                   f"{detail} state={outcome.get('state')}")
    if not outcome["found"]:
        raise HTTPException(status_code=404, detail="lab not found")
    if not outcome["retried"]:
        raise HTTPException(status_code=409, detail={"code": "not_failed", "message": "the lab is not waiting for cleanup"})
    return outcome


@router.post("/exercises/{scenario_id}/assign")
def assign_exercise(scenario_id: str, body: AssignExerciseBody, _: dict = Depends(require_user("instructor"))):
    if store_auth.get_exercise(scenario_id) is None:
        raise HTTPException(status_code=404, detail="exercise not found")
    students: list[dict[str, Any]] = []
    for sid in body.student_ids:
        u = store_auth.get_user(sid)
        if u is None:
            raise HTTPException(status_code=404, detail=f"student {sid} not found")
        students.append(u)
    for name in body.usernames:
        u = store_auth.get_user_by_username(name)
        if u is None:
            raise HTTPException(status_code=404, detail=f"student {name!r} not found")
        students.append(u)
    if not students:
        raise HTTPException(status_code=422, detail="student_ids or usernames is required")
    if any(u["role"] != "student" for u in students):
        raise HTTPException(status_code=422, detail="assignee must be a student")
    assigned = [store_auth.assign(u["id"], scenario_id) for u in {u["id"]: u for u in students}.values()]
    return {"scenario_id": scenario_id, "assigned": assigned}


@router.delete("/exercises/{scenario_id}")
def delete_exercise(scenario_id: str, _: dict = Depends(require_user("instructor"))):
    """Delete the exercise, its assignments and its flag submissions (idempotent). The scenario is kept, and so
    the call also works when the scenario itself is already gone."""
    return store_auth.delete_exercise(scenario_id)


def _target_student(scenario_id: str, body: StudentTargetBody) -> int | None:
    """The student id to act on, or None for all students."""
    if store_auth.get_exercise(scenario_id) is None:
        raise HTTPException(status_code=404, detail="exercise not found")
    if body.all == (body.student_id is not None):
        raise HTTPException(status_code=422, detail="give either student_id or all=true")
    return body.student_id


@router.post("/exercises/{scenario_id}/unassign")
def unassign_exercise(scenario_id: str, body: StudentTargetBody, _: dict = Depends(require_user("instructor"))):
    """Revoke the exercise from one student or from all. Recorded attempts are kept."""
    target = _target_student(scenario_id, body)
    return {"scenario_id": scenario_id, "removed": store_auth.unassign(scenario_id, target)}


@router.post("/exercises/{scenario_id}/reset")
def reset_exercise_progress(scenario_id: str, body: StudentTargetBody,
                            _: dict = Depends(require_user("instructor"))):
    """Clear the recorded attempts and solved state of one student or of all. Assignments are kept."""
    target = _target_student(scenario_id, body)
    return {"scenario_id": scenario_id, "removed": store_auth.reset_progress(scenario_id, target)}


@router.get("/students")
def list_students(_: dict = Depends(require_user("instructor"))):
    return {"students": [{"id": u["id"], "username": u["username"]} for u in store_auth.list_users("student")]}


@router.get("/progress")
def progress(_: dict = Depends(require_user("instructor"))):
    return {"progress": store_auth.exercise_progress()}


# ---------- student ----------

def _student_exercise(student_id: int, scenario_id: str | None) -> dict[str, Any]:
    mine = store_auth.assigned_exercises(student_id)
    if scenario_id is not None:
        mine = [e for e in mine if e["scenario_id"] == scenario_id]
    if not mine:
        raise HTTPException(status_code=404, detail={"code": "no_exercise",
                                                     "message": "no exercise is assigned to you"})
    return mine[-1]                      # the most recent assignment, as the lab uses


@student_router.get("/exercise")
def my_exercise(user: dict = Depends(require_user("student"))):
    mine = store_auth.assigned_exercises(user["id"])
    if not mine:
        return {"exercise": None}
    ex = mine[-1]
    return {"exercise": {"scenario_id": ex["scenario_id"], "title": ex["title"], "difficulty": ex["difficulty"],
                         "description": ex["description"], **_student_objective(ex, user["id"]),
                         **store_auth.exercise_score(user["id"], ex["scenario_id"])}}


def _student_objective(exercise: dict[str, Any], student_id: int) -> dict[str, Any]:
    """What a student is told to look for: the kind of objective only. No host, path, table or state of
    anyone else's lab. The page turns the kind into its own wording.

    The kind is the one of the student's own lab round when there is one (the lab keeps what it was
    deployed with), otherwise the one recorded with the exercise. The editable plan is not consulted."""
    if exercise["flag_source"] != store_auth.PLANTED:
        return {}
    kind = rounds.student_objective_kind(exercise["scenario_id"], student_id) or exercise.get("objective_kind")
    return {"objective": {"kind": kind if kind in profiles.OBJECTIVE_KINDS else "capture_artifact"}}


@student_router.post("/flag")
def submit_flag(body: FlagSubmitBody, user: dict = Depends(require_user("student"))):
    ex = _student_exercise(user["id"], body.scenario_id)
    try:
        r = store_auth.submit_flag(user["id"], ex["scenario_id"], body.value)
    except store_auth.RateLimited as e:
        raise HTTPException(status_code=429, headers={"Retry-After": str(e.retry_after)},
                            detail={"code": "rate_limited", "message": str(e), "retry_after": e.retry_after})
    except ValueError as e:
        raise HTTPException(status_code=422, detail={"code": "bad_value", "message": str(e)})
    except store_auth.FlagNotReady as e:
        # Scoring is closed for this lab round; the attempt is not counted and nothing is stored.
        raise HTTPException(status_code=409, detail={"code": "flag_not_ready", "message": str(e),
                                                     "flag_state": e.flag_state})
    except KeyError:
        raise HTTPException(status_code=404, detail={"code": "no_exercise", "message": "no exercise is assigned to you"})
    return {"scenario_id": r["scenario_id"], "correct": r["correct"], "solved": r["solved"],
            "attempts": r["attempts"], "solved_at": r["solved_at"]}
