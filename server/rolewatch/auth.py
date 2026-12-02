"""Authenticate invited pilot requests before selecting their database schema."""
import os
from functools import lru_cache
from urllib.parse import urlsplit

import jwt
from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from .store import WorkspaceNotFound, WorkspaceSchemaPending, bind_workspace, provision_workspace, workspace_id_for_subject
from .telemetry import context

def pilot_enabled() -> bool:
    mode = os.environ.get("ROLEWATCH_AUTH_MODE", "")
    if mode not in ("", "workos"):
        raise RuntimeError("ROLEWATCH_AUTH_MODE must be empty or workos")
    return mode == "workos"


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


def _resolve_token(header: str):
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

    workspace_id = workspace_id_for_subject(subject)
    if workspace_id is not None:
        return workspace_id
    email = claims.get("email")
    if claims.get("email_verified") is not True or not isinstance(email, str) or not email.strip():
        raise WorkspaceNotFound("A verified invitation is required")
    return provision_workspace(subject, invited_email=email.strip().casefold())


async def authenticated_workspace(request: Request):
    if not pilot_enabled() or (request.method == "GET" and request.url.path == "/api/health"):
        yield
        return
    try:
        workspace_id = await run_in_threadpool(_resolve_token, request.headers.get("authorization", ""))
    except WorkspaceNotFound:
        raise HTTPException(403, "An invitation is required to use Rolewatch") from None
    except WorkspaceSchemaPending:
        raise HTTPException(503, "Rolewatch is updating. Try signing in again shortly.") from None
    with bind_workspace(workspace_id), context(workspace_id=str(workspace_id)):
        yield
