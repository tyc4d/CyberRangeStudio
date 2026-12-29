"""Bearer-token auth dependencies. `Depends(require_user())` = any logged-in user;
`Depends(require_user("instructor"))` = instructors only. 401 = no/invalid/expired token, 403 = wrong role."""
from __future__ import annotations

from typing import Any, Callable

from fastapi import Depends, Header, HTTPException, Response

from app import store_auth


def bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def current_user(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    """The logged-in user for this request, or 401."""
    token = bearer_token(authorization)
    if token is None:
        raise _unauthorized("not authenticated")
    user = store_auth.get_session_user(token)
    if user is None:
        raise _unauthorized("invalid or expired session")
    return user


def require_user(role: str | None = None) -> Callable[..., dict[str, Any]]:
    if role is not None and role not in store_auth.ROLES:
        raise ValueError(f"unknown role {role!r}")

    def dep(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        user = current_user(authorization)
        if role is not None and user["role"] != role:
            raise HTTPException(status_code=403, detail=f"{role} role required")
        return user

    return dep


# Scenario work (plans, runs, validation reports, traces, evidence) carries source quotes,
# command output and file locations. It is the instructor's. Students use /api/student only.
require_instructor = require_user("instructor")
# Any signed-in user. A route that uses it must itself decide what each role may see.
require_signed_in = require_user()


def no_store(response: Response) -> None:
    """These answers carry scenario content. A shared cache must not keep them."""
    response.headers["Cache-Control"] = "no-store"


STAFF_ONLY = [Depends(require_instructor), Depends(no_store)]
