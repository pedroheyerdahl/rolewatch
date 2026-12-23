"""Profile, search criteria and résumé routes."""
from uuid import uuid4
from datetime import datetime, UTC
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from langchain_core.exceptions import ModelRefusalError
from openai import OpenAIError
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .telemetry import stage
from . import resume, screening_runs
from .api_responses import LocationCatalog, ParsedResume, SavedProfile
from .config import model_configured
from .countries import COUNTRIES, EMPLOYER_REGIONS, EMPLOYER_SUBREGIONS
from .content_hash import digest
from .criteria import SearchCriteria, Term, search_setup_error
from .store import db
from .workspace_store import profile_data, save_profile, saved_criteria

router = APIRouter()


class Fact(BaseModel):
    id: str = Field(min_length=1, max_length=96)
    text: str = Field(min_length=5, max_length=2000)


class Profile(BaseModel):
    facts: list[Fact] = Field(max_length=400)
    revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    languages: list[str] = Field(max_length=20)
    missing_skills: list[Term] | None = Field(default=None, max_length=80)
    work_history: list[resume.WorkRole] | None = Field(default=None, max_length=40)
    education: list[resume.Credential] | None = Field(default=None, max_length=40)
    certifications: list[resume.Credential] | None = Field(default=None, max_length=40)

    @field_validator("facts")
    @classmethod
    def unique_ids(cls, facts):
        if len({fact.id for fact in facts}) != len(facts):
            raise ValueError("Profile fact IDs must be unique")
        return facts


class SearchTargetPrompt(BaseModel):
    prompt: str = Field(default="", max_length=2000)


@router.post("/api/onboarding/dismiss")
def dismiss_onboarding():
    with db() as conn:
        conn.execute("""
            UPDATE profile SET data=data || '{"onboarding_hidden":true}'
            WHERE NOT data @> '{"onboarding_hidden":true}'
        """)
    return {"hidden": True}


def update_skill_gaps(profile: dict, gaps: list[str] | None):
    known = {resume.skill_name(fact).casefold() for fact in profile["facts"] if fact["id"].startswith("skill-")}
    missing = {}
    for skill in gaps if gaps is not None else profile.get("missing_skills", []):
        key = skill.casefold()
        if key not in known:
            missing.setdefault(key, skill)
    if missing:
        profile["missing_skills"] = list(missing.values())
    else:
        profile.pop("missing_skills", None)


def experience_notes(facts):
    return {fact["id"]: fact["text"] for fact in facts if fact["id"].startswith(resume.EXPERIENCE_FACT_PREFIX)}


def public_profile(data):
    profile = {key: item for key, item in data.items() if key != "criteria"}
    if "resume" in profile:
        profile["resume"] = {key: value for key, value in profile["resume"].items() if key != "imported_work"}
    return {**profile, "revision": digest(profile)}


@router.get("/api/profile", response_model=SavedProfile)
def profile():
    with db() as conn:
        saved = profile_data(conn)
        return public_profile({**saved, "facts": resume.profile_facts(saved)})


@router.put("/api/profile", response_model=SavedProfile)
def update_profile(profile: Profile):
    languages = sorted({language.strip().casefold() for language in profile.languages if language.strip()})
    with db() as conn:
        old = profile_data(conn, lock=True)
        active_facts = resume.profile_facts(old)
        active_ids = {fact["id"] for fact in active_facts}
        retired = {(fact["id"], fact["text"]) for fact in old["facts"] if fact["id"] not in active_ids}
        facts = profile.model_dump()["facts"]
        current_notes = experience_notes(active_facts)
        submitted_notes = experience_notes(facts)
        current = public_profile({**old, "facts": active_facts})
        if profile.revision != current.pop("revision"):
            added = current_notes.keys() - submitted_notes.keys()
            current["facts"] = [fact for fact in active_facts if fact["id"] not in added]
            # Rebase drafts over newly captured answers when the rest of the profile agrees.
            if (not submitted_notes.items() <= current_notes.items()
                    or (profile.revision is not None and profile.revision != digest(current))):
                raise HTTPException(409, "Your profile changed. Reload Profile before saving these edits.")
            facts.extend(fact for fact in active_facts if fact["id"] in added)
        else:
            for fact in facts:
                if fact["id"] in submitted_notes and current_notes.get(fact["id"]) != fact["text"]:
                    fact["id"] = f"manual-{uuid4()}"
        saved = {**old, "facts": facts, "languages": languages}
        for key in ("work_history", "education", "certifications"):
            rows = getattr(profile, key)
            if rows is not None:
                saved[key] = [row.model_dump() for row in rows]
        saved["facts"] = resume.profile_facts(saved)
        # An older client can resubmit a duplicate after editing its structured source.
        if any((fact["id"], fact["text"]) in retired for fact in saved["facts"]):
            raise HTTPException(409, "Refresh Profile and apply your edits again to update older screening notes.")
        update_skill_gaps(saved, profile.missing_skills)
        save_profile(conn, saved)
    return public_profile(saved)


@router.get("/api/countries", response_model=LocationCatalog)
def countries():
    return {"countries": COUNTRIES["names"], "regions": EMPLOYER_REGIONS, "subregions": EMPLOYER_SUBREGIONS}


@router.get("/api/criteria", response_model=SearchCriteria)
def get_criteria():
    with db() as conn:
        return saved_criteria(conn)


@router.post("/api/profile/work-suggestions", response_model=resume.SearchTargetSuggestions)
def work_suggestions(request: SearchTargetPrompt, http_request: Request):
    if not model_configured():
        http_request.state.reason = "model_unconfigured"
        raise HTTPException(503, "AI suggestions are unavailable. You can enter your own titles and responsibilities below.")
    with db() as conn:
        data = profile_data(conn)
    if not any(data.get(key) for key in ("facts", "work_history", "education", "certifications")):
        http_request.state.reason = "profile_evidence_missing"
        raise HTTPException(422, "Import a résumé or add and save profile experience first.")
    try:
        with stage("search_suggestions", provider="model"):
            return resume.suggest_search_targets(data, request.prompt)
    except (OpenAIError, ModelRefusalError, ValueError) as exc:
        http_request.state.reason = "suggestions_failed"
        raise HTTPException(502, "Could not suggest search targets. Try again or enter your own titles and responsibilities.") from exc


class SearchCriteriaRequest(SearchCriteria):
    model_config = ConfigDict(extra="forbid")


@router.put("/api/criteria", response_model=SearchCriteria)
def update_criteria(criteria: SearchCriteriaRequest):
    settings = criteria.model_dump()
    if error := search_setup_error(settings):
        raise HTTPException(422, error)
    with db() as conn:
        screening_runs.save_criteria(conn, settings)
    return settings


def preview_resume(text: str, filename: str):
    with db() as conn:
        current = profile_data(conn)
    return resume.preview(current, text, filename)


async def _resume_text(request: Request):
    """The text and file name of the résumé in the request body."""
    content_type = request.headers.get("content-type", "").split(";")[0]
    docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if content_type not in ("application/pdf", docx, "text/plain"):
        request.state.reason = "unsupported_content_type"
        raise HTTPException(415, "Choose a PDF, DOCX, or TXT file.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > resume.MAX_RESUME_BYTES:
            request.state.reason = "resume_too_large"
            raise HTTPException(413, "Choose a résumé file that is 5 MB or smaller.")
        body.extend(chunk)
    try:
        if content_type == "application/pdf":
            text = await run_in_threadpool(resume.pdf_text, bytes(body))
            default = "Résumé.pdf"
        elif content_type == docx:
            text = await run_in_threadpool(resume.docx_text, bytes(body))
            default = "Résumé.docx"
        else:
            try:
                text = bytes(body).decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ValueError("Save the TXT file with UTF-8 encoding and upload it again.") from exc
            default = "Résumé.txt"
    except ValueError as exc:
        request.state.reason = "resume_parse_invalid"
        raise HTTPException(422, str(exc)) from exc
    return text, unquote(request.headers.get("x-resume-name", default))


async def read_resume(request: Request, read, *args):
    text, filename = await _resume_text(request)
    try:
        with stage("resume_preview"):
            return await run_in_threadpool(read, text, filename, *args)
    except resume.ExtractionFailed as exc:
        request.state.reason = "resume_dependency_unavailable"
        raise HTTPException(503, "Could not prepare a résumé draft. Try again or add your experience manually in Profile.") from exc
    except ValueError as exc:
        request.state.reason = "resume_invalid"
        raise HTTPException(422, str(exc)) from exc


@router.post("/api/profile/resume/preview", response_model=ParsedResume)
async def create_resume_preview(request: Request):
    return await read_resume(request, preview_resume)


@router.put("/api/profile/resume", response_model=SavedProfile)
def save_resume(request: resume.ResumeImport):
    # Reject stale drafts before saving can silently discard their standalone experience.
    if request.candidates:
        raise HTTPException(422, "This résumé draft is from an older version. Refresh the page and autofill it again.")
    with db() as conn:
        old = profile_data(conn, lock=True)
        try:
            saved = resume.merge(old, request, datetime.now(UTC).isoformat())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        update_skill_gaps(saved, None)
        save_profile(conn, saved)
    return public_profile(saved)
