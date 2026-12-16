"""Select a workspace for each authenticated or local request."""
import os
from functools import lru_cache
from urllib.parse import urlsplit

import jwt
from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from psycopg import Error as DatabaseError

from .config import LOCAL_WORKSPACE_ID, admin_subject, pilot_enabled
from .invitation_email import FIRST_MATCHES
from .store import (
    SignupCapacityReached, WorkspaceBlocked, WorkspaceNotFound, bind_workspace, provision_workspace,
    record_workspace_activity, workspace_id_for_subject,
)
from .telemetry import context, event

EXISTING_SESSION_PATH = "/api/session/existing"
ACCESS_PATH = "/api/session/access"


def local_workspace_id():
    return None if pilot_enabled() else LOCAL_WORKSPACE_ID


def is_admin(request: Request) -> bool:
    subject = admin_subject()
    return bool(subject and getattr(request.state, "auth_subject", None) == subject)


def workos_config() -> tuple[str, str, str]:
    issuer = os.environ.get("WORKOS_ISSUER", "")
    jwks_url = os.environ.get("WORKOS_JWKS_URL", "")
    client_id = os.environ.get("WORKOS_CLIENT_ID", "")
    if not all(urlsplit(url).scheme == "https" and urlsplit(url).hostname for url in (issuer, jwks_url)):
        raise RuntimeError("WORKOS_ISSUER and WORKOS_JWKS_URL must be configured HTTPS URLs")
    if not client_id:
        raise RuntimeError("WORKOS_CLIENT_ID must be configured")
    return issuer, jwks_url, client_id


@lru_cache(maxsize=4)
def _jwks(url):
    return jwt.PyJWKClient(url, timeout=4)


def _resolve_token(header: str, *, existing_only: bool = False):
    def unauthorized():
        return HTTPException(401, "Sign in to Rolewatch", headers={"WWW-Authenticate": "Bearer"})

    scheme, _, token = header.partition(" ")
    if scheme.casefold() != "bearer" or not token or len(token) > 8192:
        raise unauthorized()
    issuer, jwks_url, client_id = workos_config()
    try:
        key = _jwks(jwks_url).get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"], issuer=issuer,
                            options={"verify_aud": False, "require": ["exp", "iat", "iss", "sub", "sid", "auth_time"]})
    except jwt.PyJWKClientConnectionError:
        raise HTTPException(503, "Sign-in verification is unavailable") from None
    except jwt.PyJWTError:
        raise unauthorized() from None
    subject = claims["sub"]
    if (claims.get("client_id") != client_id or not subject.startswith("user_")
            or not isinstance(claims["sid"], str) or not claims["sid"]
            or type(claims["auth_time"]) not in (int, float)
            or claims.get("sub_profile", "user") != "user" or "sub_type" in claims):
        raise unauthorized()

    email = claims.get("email")
    email = email.strip().casefold() if claims.get("email_verified") is True and isinstance(email, str) else ""
    workspace_id = workspace_id_for_subject(subject)
    workspace_created = False
    if workspace_id is None:
        if existing_only:
            raise HTTPException(412, "Finish signing up on Rolewatch")
        if not email:
            raise WorkspaceNotFound("A verified email address is required")
        workspace_id, workspace_created = provision_workspace(subject, email)
    return workspace_id, subject, email, workspace_created


async def authenticated_workspace(request: Request):
    local_workspace = local_workspace_id()
    if local_workspace is not None:
        with bind_workspace(local_workspace), context(workspace_id=str(local_workspace)):
            yield
        return
    if (request.method, request.url.path) in {
        ("GET", "/api/health"), ("GET", "/api/countries"), ("GET", "/api/web-bot-auth/directory"),
        ("POST", "/internal/invite-requests"),
        ("POST", "/internal/product-feedback"),
        ("GET", "/internal/guest-preview"),
        ("GET", "/internal/guest-preview/status"),
        ("POST", "/internal/guest-preview"), ("POST", "/internal/guest-preview/resume"),
    }:
        yield
        return
    try:
        workspace_id, subject, email, workspace_created = await run_in_threadpool(
            _resolve_token, request.headers.get("authorization", ""),
            existing_only=request.url.path == EXISTING_SESSION_PATH,
        )
    except WorkspaceNotFound:
        raise HTTPException(403, "An invitation is required to use Rolewatch") from None
    except WorkspaceBlocked as exc:
        raise HTTPException(423, str(exc)) from None
    except SignupCapacityReached:
        raise HTTPException(409, "The Rolewatch pilot is full") from None
    request.state.auth_subject = subject
    request.state.workspace_created = workspace_created
    with bind_workspace(workspace_id), context(workspace_id=str(workspace_id)):
        yield
        sign_in = request.url.path in ("/api/session", EXISTING_SESSION_PATH)
        # Each page load checks access, so reading the inbox keeps an account active and matched.
        if sign_in or request.url.path == ACCESS_PATH or request.method in ("POST", "PUT", "PATCH", "DELETE"):
            try:
                locale = request.headers.get("x-rolewatch-locale")
                await run_in_threadpool(record_workspace_activity, workspace_id, email if sign_in and email else None,
                                        locale if locale in FIRST_MATCHES else None)
            except DatabaseError:
                event("workspace_activity_failed", level="warn", reason="database_error")
