"""Who may call the API: one source-address rule for HTTP and WebSocket, plus an origin rule for WebSocket."""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from app import config

CORS_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]


def source_allowed(host: str | None) -> bool:
    """False for callers outside config.ALLOWED_CIDRS (loopback + LAN by default)."""
    try:
        ip = ipaddress.ip_address(host) if host else None
    except ValueError:
        ip = None  # non-TCP peer (unix socket, in-process test client)
    if ip is None:
        return True
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return any(ip in net for net in config.ALLOWED_CIDRS)


def origin_allowed(origin: str | None, host_header: str | None) -> bool:
    """Whether a page of this origin may open a WebSocket. Without this, any website could read it through a LAN user's browser."""
    if not origin:
        return True  # not a browser; the source address rule still applies
    if origin in CORS_ORIGINS or origin in config.WS_ALLOWED_ORIGINS:
        return True
    try:
        name = urlsplit(origin).hostname
        own = urlsplit(f"//{host_header}").hostname if host_header else None
    except ValueError:
        return False
    if not name:
        return False
    if name == "localhost" or name == own:
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return source_allowed(name)  # the dev proxy rewrites Host, so a LAN page arrives with its own address here


class WebSocketGuard:
    """Refuse a WebSocket before it is accepted (HTTP 403). ``@app.middleware("http")`` does not see WebSockets."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "websocket":
            headers = {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope.get("headers", [])}
            client = scope.get("client")
            if not source_allowed(client[0] if client else None) or not origin_allowed(headers.get("origin"), headers.get("host")):
                await receive()
                await send({"type": "websocket.close", "code": 1008, "reason": "not allowed"})
                return
        await self.app(scope, receive, send)
