"""CyberRange API. Single FastAPI process. Routers are owned per-module (see docs/decisions/0001)."""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.llm import budget
from app.net_guard import CORS_ORIGINS, WebSocketGuard, source_allowed

app = FastAPI(title="CyberRange API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(WebSocketGuard)


@app.middleware("http")
async def restrict_source_ip(request: Request, call_next):
    """Reject callers outside config.ALLOWED_CIDRS (loopback + LAN by default)."""
    if not source_allowed(request.client.host if request.client else None):
        return JSONResponse({"detail": "source address not allowed"}, status_code=403)
    return await call_next(request)


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/budget")
def budget_status():
    return budget.summary()


# --- module routers; each is implemented by its owning worker ---
# Import guarded so the app still boots if a router has an import error during parallel dev.
def _safe_include(module_path: str, attr: str = "router") -> str:
    try:
        mod = __import__(module_path, fromlist=[attr])
        app.include_router(getattr(mod, attr))
        return "ok"
    except Exception as e:  # pragma: no cover
        return f"skipped: {type(e).__name__}: {e}"


ROUTER_STATUS = {
    "ingest": _safe_include("app.routers.ingest"),       # module 1-2  (CTI backend)
    "scenario": _safe_include("app.routers.scenario"),   # module 3    (scenario)
    "planning": _safe_include("app.routers.planning"),   # module 4-5  (scenario)
    "iac": _safe_include("app.routers.iac"),             # module 6    (infra)
    "deploy": _safe_include("app.routers.deploy"),       # module 7    (infra)
    "validate": _safe_include("app.routers.validate"),   # module 8    (infra)
    "attackflow": _safe_include("app.routers.attackflow"), # module 1-3 (Attack Flow STIX)
    "poc": _safe_include("app.routers.poc"),             # module 9    (poc discovery/validation/export)
    "auth": _safe_include("app.routers.auth"),           # student platform: auth & identity
    "student": _safe_include("app.routers.student"),     # student platform: per-student labs
    "instructor_labs": _safe_include("app.routers.student", "instructor_router"),
    "exercises": _safe_include("app.routers.exercises"),                    # student platform: exercise catalog
    "exercise_flag": _safe_include("app.routers.exercises", "student_router"),  # student platform: flag scoring
}


@app.get("/api/_routers")
def routers_status():
    return ROUTER_STATUS
