"""Auth & identity API (student-platform workstream 1): login/logout/me, and instructor-only user,
assignment and per-scenario flag management. Existing module routes are not gated here."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from app import store, store_auth
from app.auth import bearer_token, require_user

router = APIRouter(prefix="/api/auth", tags=["auth"])

# First boot: make sure one instructor exists (idempotent).
store_auth.seed_instructor()


class LoginBody(BaseModel):
    username: str
    password: str


class CreateUserBody(BaseModel):
    username: str
    password: str
    role: Literal["student", "instructor"] = "student"


class AssignBody(BaseModel):
    student_id: int | None = None
    username: str | None = None
    scenario_id: str


class FlagBody(BaseModel):
    scenario_id: str
    value: str


def _public(user: dict[str, Any]) -> dict[str, Any]:
    return {"id": user["id"], "username": user["username"], "role": user["role"]}


@router.post("/login")
def login(body: LoginBody):
    user = store_auth.authenticate(body.username, body.password)
    if user is None:
        raise HTTPException(status_code=401, detail="invalid username or password")
    session = store_auth.create_session(user["id"])
    return {"token": session["token"], "role": user["role"], "username": user["username"],
            "expires_at": session["expires_at"]}


@router.get("/me")
def me(user: dict = Depends(require_user())):
    return {"username": user["username"], "role": user["role"]}


@router.post("/logout")
def logout(authorization: str | None = Header(default=None), user: dict = Depends(require_user())):
    token = bearer_token(authorization) or ""
    store_auth.delete_session(token)
    try:
        # A socket opened with this session must not outlive it.
        from app.deploy import events
        events.revoke_session(token)
    except Exception:
        pass   # logout must never fail; each socket also checks its session before every event
    if user["role"] == "student" and not store_auth.has_live_session(user["id"]):
        # Logging out of the last session ends the student's lab (Phase 4 lifecycle).
        try:
            from app import provisioning
            provisioning.stop_lab(user["id"], reason="logout")
        except Exception:
            pass   # logout must never fail; the periodic sweep stops labs without a live session
    return {"ok": True}


@router.post("/users")
def create_user(body: CreateUserBody, _: dict = Depends(require_user("instructor"))):
    try:
        return _public(store_auth.create_user(body.username, body.password, body.role))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except KeyError:
        raise HTTPException(status_code=409, detail="username already exists")


@router.post("/assign")
def assign(body: AssignBody, _: dict = Depends(require_user("instructor"))):
    if body.student_id is not None:
        student = store_auth.get_user(body.student_id)
    elif body.username:
        student = store_auth.get_user_by_username(body.username)
    else:
        raise HTTPException(status_code=422, detail="student_id or username is required")
    if student is None:
        raise HTTPException(status_code=404, detail="student not found")
    if student["role"] != "student":
        raise HTTPException(status_code=422, detail="assignee must be a student")
    if store.get(body.scenario_id) is None:
        raise HTTPException(status_code=404, detail="scenario not found")
    return store_auth.assign(student["id"], body.scenario_id)


@router.post("/flag")
def set_flag(body: FlagBody, _: dict = Depends(require_user("instructor"))):
    if store.get(body.scenario_id) is None:
        raise HTTPException(status_code=404, detail="scenario not found")
    try:
        # The value is never echoed back.
        return store_auth.set_flag(body.scenario_id, body.value)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
