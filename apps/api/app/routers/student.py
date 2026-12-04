"""Student lab API (student-platform Phase 4): each student's own isolated training lab.

Students: GET/POST /api/student/lab[...] act only on the caller's own lab.
Instructors: GET /api/instructor/labs lists every live lab (no keys).
Exercise catalog, flags and scoring are Phase 5 and are not here.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from app import provisioning
from app.auth import require_user

router = APIRouter(prefix="/api/student", tags=["student"])
instructor_router = APIRouter(prefix="/api/instructor", tags=["instructor"])

router.add_event_handler("startup", provisioning.start_sweeper)
router.add_event_handler("shutdown", provisioning.stop_sweeper)


class StartBody(BaseModel):
    scenario_id: str | None = None


def _lab_error(exc: provisioning.LabError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message})


@router.get("/lab")
def get_lab(user: dict = Depends(require_user("student"))):
    return provisioning.lab_view(user["id"])


@router.post("/lab/start")
def start_lab(body: StartBody | None = None, user: dict = Depends(require_user("student"))):
    try:
        return provisioning.start_lab(user["id"], body.scenario_id if body else None)
    except provisioning.LabError as exc:
        raise _lab_error(exc)


@router.post("/lab/stop")
def stop_lab(user: dict = Depends(require_user("student"))):
    return provisioning.stop_lab(user["id"], reason="student")


@router.get("/lab/key", response_class=PlainTextResponse)
def lab_key(user: dict = Depends(require_user("student"))):
    """The caller's own private key, only while their lab is ready. Never cached."""
    found = provisioning.private_key(user["id"])
    if found is None:
        raise HTTPException(status_code=404, detail={"code": "key_unavailable",
                                                     "message": "no key is available for your lab"})
    filename, key = found
    return PlainTextResponse(key, headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                           "Cache-Control": "no-store", "Pragma": "no-cache"})


@instructor_router.get("/labs")
def list_labs(_: dict = Depends(require_user("instructor"))):
    return {"labs": provisioning.list_live(), "capacity": provisioning.capacity()}
