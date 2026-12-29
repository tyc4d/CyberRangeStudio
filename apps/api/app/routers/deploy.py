"""Module 7: controlled local Docker Compose lifecycle."""
from typing import Any

from pydantic import BaseModel
from fastapi import APIRouter, Depends, HTTPException

from app import store
from app.auth import require_user
from app.deploy import manager
from app.iac.generator import PlanError, inventory_confirmation_message, inventory_plan_blockers, validate_id
from app.planner.approval import topology_approval_state

router = APIRouter(prefix="/api/deploy", tags=["deploy"])


class UpRequest(BaseModel):
    test_approved: bool = False
    expose: str = "internal"
    lan_host: str | None = None


class ResetRequest(BaseModel):
    test_approved: bool = False


def _validate(scenario_id: str) -> str:
    try:
        return validate_id(scenario_id)
    except PlanError as exc:
        raise HTTPException(status_code=422, detail=exc.errors)


def _require_topology_approval(scenario_id: str) -> None:
    """Refuse deployment unless the topology approval still matches the current scenario."""
    ir = store.get(scenario_id)
    state = topology_approval_state(ir)
    if not state["approved"]:
        manager.record(scenario_id, "up", "rejected", {"reason": "topology not approved"})
        raise HTTPException(status_code=409, detail="topology approval required: POST /api/planning/{id}/topology/approve before deploying")
    if not state["deployable"]:
        manager.record(scenario_id, "up", "rejected", {"reason": state["message"], "approval": state})
        raise HTTPException(status_code=409, detail={
            "code": "approval_stale",
            "message": state["message"],
            "approval": state,
        })


def _with_approval_state(scenario_id: str, result: dict[str, Any]) -> dict[str, Any]:
    """Expose the same approval verdict beside live status and preflight data."""
    return {**result, "approval": topology_approval_state(store.get(scenario_id))}


@router.post("/{scenario_id}/up")
def deploy_up(scenario_id: str, request: UpRequest):
    scenario_id = _validate(scenario_id)
    if request.test_approved is not True:
        manager.record(scenario_id, "up", "rejected", {"reason": "explicit deployment test approval required"})
        raise HTTPException(status_code=400, detail="explicit deployment test approval required: send test_approved=true")
    if request.expose not in {"internal", "lan"}:
        raise HTTPException(status_code=400, detail="expose must be 'internal' or 'lan'")
    if request.lan_host is not None and request.expose != "lan":
        raise HTTPException(status_code=400, detail="lan_host is only valid when expose='lan'")
    _require_topology_approval(scenario_id)
    ir = store.get(scenario_id)
    blockers = inventory_plan_blockers(ir)
    if blockers:
        message = inventory_confirmation_message(blockers)
        manager.record(scenario_id, "up", "rejected", {
            "reason": "inventory selection or topology needs review", "blockers": blockers,
        })
        raise HTTPException(status_code=409, detail={
            "code": blockers[0]["code"],
            "message": message,
            "blockers": blockers,
        })
    try:
        result = manager.do_up(scenario_id, request.expose, request.lan_host)
    except PlanError as exc:
        raise HTTPException(status_code=400, detail=exc.errors) from exc
    if not result["ok"]:
        raise HTTPException(status_code=503, detail=result)
    return result


@router.get("/{scenario_id}/preflight")
def deployment_preflight(scenario_id: str):
    """Read-only pre-deployment check: IaC state, host isolation support, host capacity,
    and whether deploying now would rebuild an environment that is already running."""
    scenario_id = _validate(scenario_id)
    return _with_approval_state(scenario_id, manager.deploy_preflight(scenario_id))


@router.get("/{scenario_id}/status")
def deployment_status(scenario_id: str):
    scenario_id = _validate(scenario_id)
    return _with_approval_state(scenario_id, manager.do_status(scenario_id))


@router.get("/{scenario_id}/health")
def deployment_health(scenario_id: str):
    scenario_id = _validate(scenario_id)
    return manager.do_health(scenario_id)


@router.post("/{scenario_id}/down")
def deployment_down(scenario_id: str):
    scenario_id = _validate(scenario_id)
    result = manager.do_down(scenario_id)
    if not result["ok"]:
        raise HTTPException(status_code=503, detail=result)
    return result


@router.post("/{scenario_id}/reset")
def deployment_reset(scenario_id: str, request: ResetRequest):
    """Rollback an active Proxmox worker to its verified deployed snapshot."""
    scenario_id = _validate(scenario_id)
    if request.test_approved is not True:
        manager.record(scenario_id, "reset", "rejected", {"reason": "explicit reset approval required"})
        raise HTTPException(status_code=400, detail="explicit reset approval required: send test_approved=true")
    result = manager.do_reset(scenario_id)
    if not result["ok"]:
        raise HTTPException(status_code=503, detail=result)
    return result


class WindowsUpRequest(BaseModel):
    test_approved: bool = False


_instructor = require_user("instructor")


def _windows_target(scenario_id: str, host_id: str) -> tuple[str, str]:
    """Validated ids of an existing scenario. Callers are already authenticated as an instructor."""
    scenario_id = _validate(scenario_id)
    try:
        host_id = validate_id(host_id)
    except PlanError as exc:
        raise HTTPException(status_code=422, detail=exc.errors)
    if store.get(scenario_id) is None:
        raise HTTPException(status_code=404, detail="scenario not found")
    return scenario_id, host_id


@router.post("/{scenario_id}/windows/{host_id}/up")
def windows_up(scenario_id: str, host_id: str, request: WindowsUpRequest, user: dict = Depends(_instructor)):
    """Instructor only. Deploy ONE isolated Windows VM host (linked clone of the protected template) that the
    generated plan of this scenario names. Needs explicit test approval and a current topology approval."""
    scenario_id, host_id = _windows_target(scenario_id, host_id)
    if request.test_approved is not True:
        manager.record(scenario_id, "up", "rejected",
                       {"reason": "explicit deployment test approval required", "deploy_mode": "windows-target",
                        "host_id": host_id, "requested_by": user["username"]})
        raise HTTPException(status_code=400, detail="explicit deployment test approval required: send test_approved=true")
    _require_topology_approval(scenario_id)
    try:
        result = manager.do_up_windows_target(scenario_id, host_id)
    except PlanError as exc:
        raise HTTPException(status_code=400, detail=exc.errors) from exc
    if not result["ok"]:
        raise HTTPException(status_code=503, detail=result)
    return result


@router.post("/{scenario_id}/windows/{host_id}/down")
def windows_down(scenario_id: str, host_id: str, _: dict = Depends(_instructor)):
    """Instructor only. Remove the Windows VM of this scenario host. A host that is not a windows-target VM of
    this scenario is refused (400) and nothing is touched."""
    scenario_id, host_id = _windows_target(scenario_id, host_id)
    try:
        result = manager.do_down_windows_target(scenario_id, host_id)
    except PlanError as exc:
        raise HTTPException(status_code=400, detail=exc.errors) from exc
    if not result["ok"]:
        raise HTTPException(status_code=503, detail=result)
    return result


@router.get("/{scenario_id}/windows/{host_id}/health")
def windows_health(scenario_id: str, host_id: str, _: dict = Depends(_instructor)):
    """Instructor only. Read-only QGA health of a Windows VM host: OS readiness only, never exploit/AD/Horizon
    success."""
    scenario_id, host_id = _windows_target(scenario_id, host_id)
    if not manager.is_windows_vm_host(scenario_id, host_id):
        raise HTTPException(status_code=404, detail="this host is not a windows-target VM of this scenario")
    return manager.windows_vm_health(scenario_id, host_id)


@router.get("/{scenario_id}/records")
def deployment_records(scenario_id: str, limit: int = 100):
    scenario_id = _validate(scenario_id)
    return {"scenario_id": scenario_id, "records": manager.records(scenario_id, limit)}
