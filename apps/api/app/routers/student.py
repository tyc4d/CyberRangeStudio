"""Student lab API (student-platform Phase 4): each student's own lab.

Students: GET/POST /api/student/lab[...] act only on the caller's own lab. POST /api/student/lab/exec
runs one command in that lab (in-browser terminal, via the guest agent; no SSH); in kali-lab mode that is the
Kali VM. GET /api/student/lab/brief describes the mission and targets of a kali-lab.
Instructors: GET /api/instructor/labs lists every live lab.
Exercise catalog, flags and scoring are Phase 5 and are not here.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from app import provisioning
from app.auth import require_user

router = APIRouter(prefix="/api/student", tags=["student"])
instructor_router = APIRouter(prefix="/api/instructor", tags=["instructor"])

router.add_event_handler("startup", provisioning.start_sweeper)
router.add_event_handler("shutdown", provisioning.stop_sweeper)


class StartBody(BaseModel):
    scenario_id: str | None = None


class ExecBody(BaseModel):
    command: str          # length and content are checked by provisioning.exec_in_lab (coded errors)


def _lab_error(exc: provisioning.LabError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message})


@router.get("/lab")
def get_lab(user: dict = Depends(require_user("student"))):
    return provisioning.lab_view(user["id"])


@router.get("/lab/brief")
def get_lab_brief(response: Response, user: dict = Depends(require_user("student"))):
    """Mission briefing, attack machine and targets of the caller's own lab."""
    response.headers["Cache-Control"] = "no-store"
    try:
        return provisioning.lab_brief(user["id"])
    except provisioning.LabError as exc:
        raise _lab_error(exc)


@router.post("/lab/start")
def start_lab(body: StartBody | None = None, user: dict = Depends(require_user("student"))):
    try:
        return provisioning.start_lab(user["id"], body.scenario_id if body else None)
    except provisioning.LabError as exc:
        raise _lab_error(exc)


@router.post("/lab/stop")
def stop_lab(user: dict = Depends(require_user("student"))):
    return provisioning.stop_lab(user["id"], reason="student")


@router.post("/lab/exec")
def exec_in_lab(body: ExecBody, response: Response, user: dict = Depends(require_user("student"))):
    """Run one command in the caller's own ready lab. The response is never cached."""
    response.headers["Cache-Control"] = "no-store"
    try:
        return provisioning.exec_in_lab(user["id"], body.command)
    except provisioning.LabError as exc:
        raise _lab_error(exc)


@instructor_router.get("/labs")
def list_labs(_: dict = Depends(require_user("instructor"))):
    return {"labs": provisioning.list_live(), "capacity": provisioning.capacity()}
