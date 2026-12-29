"""Module 7: controlled local Docker Compose lifecycle."""
from typing import Any

import anyio
from pydantic import BaseModel
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from app import store
from app.deploy import events, manager
from app.iac.generator import PlanError, inventory_confirmation_message, inventory_plan_blockers, validate_id
from app.planner.approval import topology_approval_state

from app import store_auth  # noqa: E402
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


@router.get("/{scenario_id}/records")
def deployment_records(scenario_id: str, limit: int = 100):
    scenario_id = _validate(scenario_id)
    return {"scenario_id": scenario_id, "records": manager.records(scenario_id, limit)}


@router.websocket("/{scenario_id}/events")
async def deployment_events(websocket: WebSocket, scenario_id: str):
    """Stage events of the current or last deployment, then live ones. Read-only.

    Access is the same as for the REST routes here: the source-address rule, applied to
    WebSockets by ``app.net_guard.WebSocketGuard``.
    """
    try:
        scenario_id = validate_id(scenario_id)
    except PlanError:
        await websocket.close(code=1008)
        return
    # Browsers cannot set headers on a WebSocket: the session token comes as the subprotocol
    # "cr.bearer.<token>" beside "cr-events". Free-form failure text can name where a flag is, so:
    # a scenario with a planted exercise is for an instructor session only (like its REST routes), and
    # anyone else, on any scenario, gets the events without their detail text.
    offered = list(websocket.scope.get("subprotocols") or [])
    token = next((item[len("cr.bearer."):] for item in offered if item.startswith("cr.bearer.")), "")
    viewer = store_auth.get_session_user(token)
    instructor = viewer is not None and viewer["role"] == "instructor"
    try:
        planted = scenario_id in store_auth.planted_scenario_ids()
    except Exception:
        planted = True
    if planted and not instructor:
        await websocket.close(code=1008)
        return
    await websocket.accept(subprotocol="cr-events" if "cr-events" in offered else None)
    queue, replay = events.subscribe(scenario_id)

    def visible(event: dict[str, Any]) -> dict[str, Any]:
        return event if instructor or not event.get("detail") else {**event, "detail": None}

    async def send() -> None:
        try:
            await websocket.send_json({"type": "replay", "events": [visible(event) for event in replay]})
            while True:
                await websocket.send_json(visible(await queue.get()))
        except (WebSocketDisconnect, RuntimeError):
            pass  # the client has gone; the receive loop below ends for the same reason

    try:
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(send)
            while (await websocket.receive())["type"] != "websocket.disconnect":
                pass  # nothing is accepted from the client
            tasks.cancel_scope.cancel()
    finally:
        events.unsubscribe(scenario_id, queue)
