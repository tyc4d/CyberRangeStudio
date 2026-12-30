import json
"""Module 7: controlled local Docker Compose lifecycle."""
from typing import Any

import anyio
from pydantic import BaseModel
from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect

from app import store
from app.auth import SOCKET_PROTOCOL, STAFF_ONLY, instructor_session, require_instructor_socket
from app.deploy import events, manager
from app.iac.generator import PlanError, inventory_confirmation_message, inventory_plan_blockers, validate_id
from app.planner.approval import topology_approval_state

# Instructor only. Who may call is decided here; test_approved and the topology approval are
# conditions on the operation itself and do not replace it. (Students start and stop their own
# labs through /api/student, which goes through provisioning, not through these routes.)
router = APIRouter(prefix="/api/deploy", tags=["deploy"], dependencies=STAFF_ONLY)
# The events WebSocket: the same instructor rule, checked before the socket is accepted.
socket_router = APIRouter(prefix="/api/deploy", tags=["deploy"], dependencies=[Depends(require_instructor_socket)])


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


@router.get("/{scenario_id}/stage-details")
def stage_details(scenario_id: str):
    """The detail text of the stages of the current or last run (it can hold command output).

    The events socket sends state and codes only; this is where the text is read.
    """
    return {"scenario_id": _validate(scenario_id), "details": events.details(_validate(scenario_id))}


@socket_router.websocket("/{scenario_id}/events")
async def deployment_events(websocket: WebSocket, scenario_id: str,
                            user: dict = Depends(require_instructor_socket)):
    """Stage events of the current or last deployment, then live ones. Read-only.

    Access is the same as for the REST routes here: the source-address rule (applied to
    WebSockets by ``app.net_guard.WebSocketGuard``) and an instructor session. The session
    is checked when the socket opens, before the replay, before every event, and at a fixed
    interval while idle. A logout marks the socket revoked, which shuts its gate to the
    transport at once, then cancels its sender and aborts the connection before it answers.
    A session that ends with no logout (deleted or expired) is caught by the next check; the
    one frame that had already passed its check may still go out (see docs/artex-round2-fixes.md).

    A frame carries state and codes only (``events.wire``); the gate refuses anything else. The
    detail of a stage is read with ``GET /{scenario_id}/stage-details``.
    """
    session = user.get("session")  # absent only when a test replaced the role check
    try:
        scenario_id = validate_id(scenario_id)
    except PlanError:
        await websocket.close(code=1008)
        return
    # A browser that offered the session subprotocol must get that subprotocol back.
    offered = websocket.headers.get("sec-websocket-protocol", "")
    await websocket.accept(subprotocol=SOCKET_PROTOCOL if offered.split(",")[0].strip() == SOCKET_PROTOCOL else None)
    queue, replay = events.subscribe(scenario_id, session)

    def live() -> bool:
        return not events.is_revoked(queue) and (session is None or instructor_session(session) is not None)

    # The gate to the transport. Every frame this socket sends passes here last. Once the socket
    # is revoked nothing more is handed over, whatever the sender is doing: a send that was
    # already waiting, or one that cannot be cancelled, ends here with an error instead.
    hand_over = websocket._send  # Starlette keeps the ASGI send callable here

    refused: list[bool] = []   # a frame failed the state-and-codes check: the socket ends

    async def gated(message: dict) -> None:
        if message.get("type") == "websocket.send":
            if events.is_revoked(queue):
                raise RuntimeError("the session of this socket was revoked")
            # State and codes only. A frame with any other field or any free text is not handed over,
            # whoever built it. So the one frame that can be in flight when a session ends holds no
            # command output, no quote and no evidence.
            try:
                frame = json.loads(message.get("text") or "")
            except ValueError:
                frame = None
            if not events.is_wire_frame(frame):
                refused.append(True)
                raise RuntimeError("a deploy-events frame may carry state and codes only")
        await hand_over(message)

    websocket._send = gated

    def abort() -> None:
        """Close the connection hard when the server exposes its transport (uvicorn does)."""
        transport = getattr(getattr(hand_over, "__self__", None), "transport", None)
        if transport is not None and hasattr(transport, "abort"):
            transport.abort()

    async def send() -> None:
        # The session is checked before the replay (it may have ended since the handshake), before
        # every event, and at a fixed interval while idle. A revoke cancels this task, also in the
        # middle of a send, so a send never completes after the revoke has been confirmed.
        if live():
            await websocket.send_json({"type": "replay", "events": [events.wire(event) for event in replay]})
        while live():
            event = None
            with anyio.move_on_after(events.SESSION_CHECK_SECONDS):
                event = await queue.get()
            if event is None or event is events.REVOKED:
                continue    # idle check, or woken by a revoke: the loop condition decides
            if not live():
                break
            await websocket.send_json(events.wire(event))

    try:
        async with anyio.create_task_group() as tasks:
            events.on_revoke(queue, tasks.cancel_scope.cancel, abort)

            async def sender() -> None:
                try:
                    await send()
                except (WebSocketDisconnect, RuntimeError):
                    if refused:
                        tasks.cancel_scope.cancel()   # never keep a socket open after a refused frame
                    return      # else the client has gone; the receive loop ends for the same reason
                tasks.cancel_scope.cancel()   # the session ended: stop receiving too

            tasks.start_soon(sender)
            while (await websocket.receive())["type"] != "websocket.disconnect":
                pass  # nothing is accepted from the client
            tasks.cancel_scope.cancel()
    finally:
        # The sender has ended. Confirm that to a waiting revoke first, then close.
        ended = not live()
        events.stopped(queue)
        events.unsubscribe(scenario_id, queue)
        if ended or refused:
            try:
                await websocket.close(code=1008 if ended else 1011, reason="session ended" if ended else "frame refused")
            except RuntimeError:
                pass  # already closed
