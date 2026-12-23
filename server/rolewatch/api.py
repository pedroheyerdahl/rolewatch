"""The HTTP app: its lifespan, error handling, session routes, and the api_*.py routes it includes."""
import json
import time
from uuid import UUID, uuid4
from contextlib import asynccontextmanager
from typing import get_args

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import iter_route_contexts
from fastapi.responses import JSONResponse, Response
from psycopg import Error as DatabaseError
from pydantic.json_schema import models_json_schema

from .telemetry import context, event
from . import guest_preview, screening_runs, stops, web_bot_auth
from .api_responses import ResponseSchema, SessionAccess, SessionAdmission
from .auth import EXISTING_SESSION_PATH, authenticated_workspace, is_admin, local_workspace_id, workos_config
from .config import pilot_enabled, validate_pilot_limits
from .index_store import activate_board_facts_reader
from .paid_usage import PaidUsageLimit
from .migrations import require_database_schema
from .store import WorkspaceBlocked, bind_connection_pool, connection_pool, db
from .workspace_store import ProfileTooLarge
from . import api_admin, api_guest, api_jobs, api_matching, api_profile


@asynccontextmanager
async def lifespan(app):
    local = local_workspace_id()
    if local is None:
        validate_pilot_limits()
        workos_config()
    web_bot_auth.signing_key()
    require_database_schema(local=local is not None)
    activate_board_facts_reader()
    # Signed-out previews screen on a pool of their own, so a burst of guests can't hold signed-in requests.
    with (connection_pool() as pool, connection_pool(max_size=guest_preview.POOL_SIZE) as guests,
          stops.recording()):
        app.state.connection_pool, app.state.guest_pool = pool, guests
        try:
            yield
        finally:
            app.state.connection_pool = app.state.guest_pool = None


async def use_connection_pool(request: Request):
    with bind_connection_pool(getattr(request.app.state, "connection_pool", None)):
        yield


app = FastAPI(title="Rolewatch", lifespan=lifespan,
              dependencies=[Depends(use_connection_pool, scope="function"),
                            Depends(authenticated_workspace, scope="function")])


@app.middleware("http")
async def observe_request(request: Request, call_next):
    try:
        request_id = str(UUID(request.headers.get("x-request-id", "")))
    except ValueError:
        request_id = str(uuid4())
    started = time.monotonic()
    with context(request_id=request_id):
        try:
            response = await call_next(request)
        except Exception as exc:
            request.state.reason = "database_error" if isinstance(exc, DatabaseError) else "unhandled_error"
            # The SQLSTATE names a database failure, such as 53100 for a full disk, without the statement's data.
            request.state.cause = getattr(exc, "sqlstate", None) or type(exc).__name__
            response = JSONResponse({"detail": "Internal Server Error"}, status_code=500)
        status = response.status_code
        response.headers["x-request-id"] = request_id
        event("request_completed", level="error" if status >= 500 else "info",
              method=request.method if request.method in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"} else "OTHER",
              route=getattr(request.scope.get("route"), "path", "unmatched"), status=status,
              reason=getattr(request.state, "reason", None), cause=getattr(request.state, "cause", None),
              duration_ms=round((time.monotonic() - started) * 1000))
        return response


@app.exception_handler(PaidUsageLimit)
async def provider_budget_exhausted(request: Request, exc: PaidUsageLimit):
    request.state.reason = "rate_limited"
    return JSONResponse({"detail": str(exc)}, status_code=429)


@app.exception_handler(screening_runs.RunControlError)
async def run_control_error(_request: Request, exc: screening_runs.RunControlError):
    status = {"not_found": 404, "conflict": 409}[exc.reason]
    return JSONResponse(status_code=status, content={"detail": str(exc)})


@app.exception_handler(WorkspaceBlocked)
async def workspace_blocked(_request: Request, exc: WorkspaceBlocked):
    return JSONResponse({"detail": str(exc)}, status_code=423)


@app.exception_handler(ProfileTooLarge)
async def profile_too_large(request: Request, exc: ProfileTooLarge):
    request.state.reason = "profile_too_large"
    return JSONResponse({"detail": str(exc)}, status_code=413)


@app.exception_handler(RequestValidationError)
async def observe_validation(request: Request, exc: RequestValidationError):
    request.state.reason = "validation_error"
    detail = [
        {"type": error["type"],
         "loc": error["loc"][:-1] if error["type"] == "extra_forbidden" else error["loc"],
         "msg": error["msg"].removeprefix("Value error, ")}
        for error in exc.errors()
    ]
    return JSONResponse({"detail": detail}, status_code=422)


@app.get("/api/health")
def health():
    with db(control=True) as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


@app.get("/api/web-bot-auth/directory")
def web_bot_auth_directory():
    """The crawler's signed public key directory, which the web app serves at its Web Bot Auth path."""
    if (directory := web_bot_auth.key_directory()) is None:
        raise HTTPException(404)
    body, headers = directory
    return Response(body, headers=headers)


@app.get(EXISTING_SESSION_PATH, response_model=SessionAdmission)
@app.get("/api/session", response_model=SessionAdmission)
def session(request: Request):
    if not pilot_enabled():
        raise HTTPException(404)
    return {"ok": True, "open_signup_completed": request.state.workspace_created}


@app.get("/api/session/access", response_model=SessionAccess)
def session_access(request: Request):
    if not pilot_enabled():
        raise HTTPException(404)
    return {"is_admin": is_admin(request)}


for routes in (api_jobs, api_admin, api_matching, api_profile, api_guest):
    app.include_router(routes.router)


def response_schema():
    """The declared responses as an OpenAPI document, which `npm run api-types` in web/ turns into the web's types."""
    models = {route.response_model for route in iter_route_contexts(app.routes) if getattr(route, "response_model", None)}
    flat = {model for declared in models for model in (get_args(declared) or (declared,))}
    _, schema = models_json_schema([(model, "serialization") for model in sorted(flat, key=lambda m: m.__name__)],
                                   ref_template="#/components/schemas/{model}", schema_generator=ResponseSchema)
    return {"openapi": "3.1.0", "info": {"title": "Rolewatch API responses", "version": "1"}, "paths": {},
            "components": {"schemas": schema["$defs"]}}


if __name__ == "__main__":
    print(json.dumps(response_schema(), indent=2, sort_keys=True))
