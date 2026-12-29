"""Bearer-token auth dependencies. `Depends(require_user())` = any logged-in user;
`Depends(require_user("instructor"))` = instructors only. 401 = no/invalid/expired token, 403 = wrong role."""
from __future__ import annotations

from typing import Any, Callable

from fastapi import Depends, Header, HTTPException, Response, WebSocket, WebSocketException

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

# A browser cannot set an Authorization header on a WebSocket. It offers the session as a
# subprotocol instead: ["cr-session", "<token>"]. The token is not put in the URL, so it is
# not written to access logs.
SOCKET_PROTOCOL = "cr-session"


def require_instructor_socket(websocket: WebSocket) -> dict[str, Any]:
    """The instructor behind a WebSocket, or the socket is refused before it is accepted.

    The session comes from an Authorization header (non-browser clients) or from the
    ``cr-session`` subprotocol offer. Same sessions and same role rule as the HTTP routes.
    """
    token = bearer_token(websocket.headers.get("authorization"))
    if token is None:
        offered = [part.strip() for part in websocket.headers.get("sec-websocket-protocol", "").split(",")]
        if len(offered) == 2 and offered[0] == SOCKET_PROTOCOL and offered[1]:
            token = offered[1]
    user = instructor_session(token)
    if user is None:
        raise WebSocketException(code=1008, reason="instructor session required")
    # The socket keeps the token so it can check, before each thing it sends, that the session still stands.
    return {**user, "session": token}


def instructor_session(token: str | None) -> dict[str, Any] | None:
    """The instructor behind a session token that is live right now, else None."""
    user = store_auth.get_session_user(token) if token else None
    return user if user is not None and user["role"] == "instructor" else None
