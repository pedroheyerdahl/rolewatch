"""Signed-out preview routes."""
import asyncio
import json
import time
from uuid import UUID
from typing import Annotated

from fastapi import APIRouter, Header, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict

from .telemetry import event, stage
from . import guest_preview
from .api_responses import GuestPreviewClaim, GuestPreviewOptions, GuestPreviewResult, GuestPreviewStatus, GuestResume
from .countries import COUNTRIES
from .store import bind_connection_pool
from .api_profile import read_resume

router = APIRouter()


@router.post("/internal/guest-preview/resume", response_model=GuestResume)
async def guest_resume(request: Request, x_preview_id: Annotated[UUID | None, Header()] = None):
    with bind_connection_pool(request.app.state.guest_pool):
        reservation = await run_in_threadpool(guest_preview.reserve_resume, x_preview_id) if x_preview_id else None
        preview_id, titles, skills, revision = await read_resume(request, guest_preview.read_resume, reservation)
    return {"preview_id": preview_id, "titles": titles, "skills": skills, "resume_revision": revision}


class GuestPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_id: UUID | None = None
    answers: guest_preview.Answers
    revision: UUID | None = None
    resume_revision: UUID | None = None


@router.get("/internal/guest-preview", response_model=GuestPreviewOptions)
def guest_preview_options():
    return {"countries": COUNTRIES["names"], "title_limit": guest_preview.MAX_JOB_TITLES,
            "focus_limit": guest_preview.MAX_FOCUS_AREAS}


@router.get("/internal/guest-preview/status", response_model=GuestPreviewStatus)
def guest_preview_status(preview_id: UUID, http: Request):
    with bind_connection_pool(http.app.state.guest_pool):
        return {"revision": guest_preview.revision(preview_id)}


@router.post("/internal/guest-preview", response_model=GuestPreviewResult)
async def guest_matches(request: GuestPreviewRequest, http: Request):
    progress = guest_preview.PreviewProgress(request.preview_id, time.monotonic() + guest_preview.RESPONSE_SECONDS)
    progress.revision, progress.resume_revision = request.revision, request.resume_revision
    with bind_connection_pool(http.app.state.guest_pool):
        try:
            reservation = await run_in_threadpool(guest_preview.start_match, request.answers, progress)
        except guest_preview.PreviewInProgress:
            http.state.reason = "guest_preview_in_progress"
            return Response(status_code=409)
        except guest_preview.PreviewExpired:
            http.state.reason = "guest_preview_expired"
            return Response(status_code=410)
        except guest_preview.PreviewResumeChanged:
            return Response(status_code=412)
        # Work owns the lease once admitted, even when the browser leaves.
        task = asyncio.create_task(guest_match_result(reservation, http, progress))
        task.add_done_callback(lambda finished: finished.exception() if not finished.cancelled() else None)
    if http.headers.get("accept") == "application/x-ndjson" and request.preview_id:
        return StreamingResponse(guest_match_updates(task, progress), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"})
    status, result = await asyncio.shield(task)
    return JSONResponse(result, status_code=status)


async def guest_match_result(reservation, http, progress):
    with stage("guest_preview"):
        # Shield the lease owner from HTTP cancellation. It releases the lease after its current reads settle.
        task = asyncio.create_task(run_in_threadpool(guest_preview.preview, reservation, progress))
        task.add_done_callback(lambda finished: finished.exception() if not finished.cancelled() else None)
        try:
            matches = await asyncio.wait_for(asyncio.shield(task), progress.deadline - time.monotonic())
        except TimeoutError:
            progress.timed_out = True
            matches = progress.matches
    identity = {"preview_id": str(progress.preview_id), "revision": str(progress.revision)}
    if matches is None:
        return 429, {**identity, "detail": "Previews are full for today."}
    if progress.timed_out and not matches:
        http.state.reason = "timeout"
        return 504, identity
    # Both the plain and the streamed answer send this body, so it is shaped here and not by the route.
    return 200, GuestPreviewResult(**identity, matches=matches).model_dump(mode="json")


async def guest_match_updates(task, progress):
    started = time.monotonic()
    checked = None
    yield '{"type":"searching"}\n'
    while not task.done():
        done, _ = await asyncio.wait({task}, timeout=1)
        if not done and progress.checked != checked:
            checked = progress.checked
            yield json.dumps({"type": "checking", "checked": checked}) + "\n"
    status, result = task.result()
    event("guest_preview_response", status=status, duration_ms=round((time.monotonic() - started) * 1000))
    yield json.dumps({"type": "result", "status": status, "matches": result.get("matches"),
                      "revision": result.get("revision")}) + "\n"


class GuestPreviewClaimRequest(BaseModel):
    preview_id: UUID
    revision: UUID


@router.post("/api/guest-preview/claim-selected", response_model=GuestPreviewClaim)
def claim_guest_preview(request: GuestPreviewClaimRequest):
    status = guest_preview.claim(request.preview_id, request.revision)
    return {"claimed": status == "claimed", "status": status}
