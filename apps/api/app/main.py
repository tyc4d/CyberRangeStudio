"""CyberRange API. Single FastAPI process. Routers are owned per-module (see docs/decisions/0001)."""
from __future__ import annotations

import json

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from app.flags.scrub import scrub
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


# Routes of the instructor workflow that return a scenario's plan, IaC, records or exports. For a scenario
# whose exercise uses the planted flag, these show (directly or through seed SQL, notes, Compose, a ZIP)
# where the flag is. Students work through /api/student only.
_PLAN_ROUTES = ("/api/scenario/", "/api/planning/", "/api/iac/", "/api/deploy/", "/api/poc/", "/api/validate/",
                "/api/ingest/")


def _instructor(request: Request) -> bool:
    from app import store_auth
    from app.auth import bearer_token
    user = store_auth.get_session_user(bearer_token(request.headers.get("authorization")) or "")
    return user is not None and user["role"] == "instructor"


@app.middleware("http")
async def protect_flag_placement(request: Request, call_next):
    """Where an exercise flag is planted is for instructors only.

    1. Any instructor-workflow route that names a scenario with a planted exercise needs an instructor
       session (403 otherwise): JSON, IaC text and ZIP downloads alike. No field list to keep in step.
    2. Whatever else is returned as JSON and still carries a flag placement (a scenario that has no
       exercise yet) is rewritten without it unless the caller holds an instructor session.
    Fail closed: no session, a student session and an unreadable body all count as "not an instructor"."""
    path = request.url.path
    instructor: bool | None = None
    if path.startswith(_PLAN_ROUTES):
        from app import store_auth
        try:
            protected = store_auth.planted_scenario_ids() & set(path.split("/"))
        except Exception:
            return JSONResponse({"detail": "could not check access"}, status_code=503)
        segments = path.split("/")
        if not protected and path.startswith("/api/poc/") and "export" in segments[4:5]:
            # An export bundle holds the whole Scenario IR as files, which no JSON filter reaches. When the
            # plan says where a flag goes, the bundle is for instructors, also before an exercise exists
            # and after its flag source was changed.
            from app import store
            from app.flags.profiles import has_placement_contract
            try:
                ir = store.get(segments[3])
            except Exception:
                return JSONResponse({"detail": "could not check access"}, status_code=503)
            protected = {segments[3]} if isinstance(ir, dict) and has_placement_contract(
                ir.get("environment_plan")) else set()
        if protected:
            instructor = _instructor(request)
            if not instructor:
                return JSONResponse({"detail": {"code": "instructor_required",
                                                "message": "instructor role required"}}, status_code=403)
    response = await call_next(request)
    if not response.headers.get("content-type", "").startswith("application/json"):
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    headers = {key: value for key, value in response.headers.items() if key.lower() != "content-length"}
    if b"flag_placement" in body and not (instructor if instructor is not None else _instructor(request)):
        from app.flags.profiles import hide_placement
        try:
            body = json.dumps(hide_placement(json.loads(body)), ensure_ascii=False).encode("utf-8")
        except ValueError:
            return JSONResponse({"detail": "response could not be filtered"}, status_code=500)
    return Response(content=body, status_code=response.status_code, headers=headers)


@app.exception_handler(RequestValidationError)
async def validation_error_without_input(request: Request, exc: RequestValidationError):
    """422 for a malformed request, without echoing what was sent: the rejected body can hold a flag."""
    errors = [{key: value for key, value in error.items() if key not in {"input", "ctx", "url"}}
              for error in exc.errors()]
    return JSONResponse({"detail": scrub(errors)}, status_code=422)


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
