"""What the workspace routes return. The web's types are generated from these (web/lib/api-types.ts), so a shape
changes here first. Text a person reads is sent as codes and data, and the web words it in their language."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from pydantic.json_schema import GenerateJsonSchema

from .store import APPLICATION_STAGES, STATUSES

Arrangement = Literal["remote", "hybrid", "onsite"]
RoleLevelName = Literal["entry", "mid", "senior", "staff_principal"]


class JobFit(BaseModel):
    role: Literal["target", "other", "unclear"]
    requirements: Literal["met", "gaps", "unknown", "conflict"]
    location: Literal["eligible", "excluded", "unknown"]
    pay: Literal["at_or_above_minimum", "preferred_currency", "below_minimum", "unknown"]


class WorkLocation(BaseModel):
    arrangement: Arrangement | None
    # Place names as the posting or screening gave them. `Anywhere` alone is a role with no hiring area.
    places: list[str]
    # The names come from the board's own label, where screening placed none.
    posted: bool


class JobRow(BaseModel):
    id: str
    title: str
    company: str
    work_location: WorkLocation
    salary: str | None
    status: Literal[STATUSES]
    next_action: str | None
    closed_at_stage: Literal[APPLICATION_STAGES] | None
    posting_status: Literal["Closed", "Posting closed"] | None
    outcome: str
    fit: JobFit | None
    # Why screening hid the job: a search setting, `unplaced`, or `location`. None when the fit step wrote `reason`.
    screening_criterion: str | None
    # The duty the person ruled out, when that is the criterion.
    avoided_duty: str | None
    reason: str
    review_pending: bool
    screened_out: bool
    restored: bool
    version: str
    previous_assessment: bool
    screening_stage: str | None
    status_changed_at: datetime | None
    posted_at: datetime | None
    found_at: datetime | None
    # Only in the skipped queue: the reason code the person gave, empty when they gave none.
    skip_reason: str | None = None


class JobBrowse(BaseModel):
    jobs: list[JobRow]
    has_more: bool
    inbox_revision: str


class JobCounts(BaseModel):
    review: int
    applications: int
    screened_out: int
    skipped: int


class JobQueueCounts(BaseModel):
    totals: JobCounts


class JobFacetOption(BaseModel):
    value: str
    count: int


class JobFacets(BaseModel):
    title: list[JobFacetOption]
    place: list[JobFacetOption]
    status: list[JobFacetOption]


class JobMetadata(BaseModel):
    total: int
    facets: JobFacets


class Evidence(BaseModel):
    quote: str
    fact_ids: list[str] = []
    source_url: str | None = None


class SavedFact(BaseModel):
    id: str
    text: str


class Unknown(BaseModel):
    """A setting screening could not decide, with the state of the fact it needs."""
    criterion: str
    fact: str
    state: Literal["stated", "unstated", "unread"]
    unread_cause: Literal["not_run", "deferred", "read_failed", "no_reader", "unplaced"] | None = None
    disagreement: bool = False


class JobRoleLevel(BaseModel):
    level: RoleLevelName
    quote: str
    matches_target: bool


class ProfileQuestion(BaseModel):
    experience: str
    quote: str


class RestoredScreening(BaseModel):
    """The screening a restore set aside. A skipped job that was never screened out carries only `restored_from`."""
    restored_from: Literal["skipped"] | None = None
    version: str | None = None
    outcome: str | None = None
    reason: str = ""
    screening_criterion: str | None = None
    avoided_duty: str | None = None
    evidence: list[Evidence] = []
    screening_stage: str | None = None


class AlternatePosting(BaseModel):
    id: str
    title: str
    location: str | None


class JobDetail(JobRow):
    application_event_id: int | None
    posting_clicked_at: datetime | None
    application_prompt_dismissed: bool
    posting_url: str | None
    alternate_postings: list[AlternatePosting] = []
    description: str | None
    hq_evidence: str | None
    hq_source: str | None
    location_source: str | None
    has_live_source: bool
    may_be_closed: bool
    # When the posting of an application closed, where the index recorded it.
    posting_closed_at: datetime | None
    has_current_assessment: bool
    evidence: list[Evidence]
    profile_facts: list[SavedFact]
    uncertainties: list[str]
    unknowns: list[Unknown]
    review_question: str | None
    profile_question: ProfileQuestion | None
    role_level: JobRoleLevel | None
    restored_screening: RestoredScreening | None


class FeedbackEvidence(BaseModel):
    reason: str = ""
    screening_criterion: str | None = None
    avoided_duty: str | None = None
    evidence: list[Evidence] = []


class FeedbackEntry(BaseModel):
    id: int
    job_id: str
    title: str
    company: str
    action: Literal["skip", "restore"]
    source: str
    reason: str
    evidence: FeedbackEvidence
    created_at: datetime


class ScreeningFeedback(BaseModel):
    entries: list[FeedbackEntry]


class Skipped(BaseModel):
    skipped: bool
    decision_id: int


class Restored(BaseModel):
    restored: bool
    decision_id: int | None = None


class ApplicationSaved(BaseModel):
    status: Literal[STATUSES]
    event_id: int | None


class OnboardingStatus(BaseModel):
    brief_saved: bool
    has_evidence: bool
    search_completed: bool
    hidden: bool


class IndexRefresh(BaseModel):
    refreshed_at: datetime
    next_refresh_after: datetime
    open_jobs: int | None
    sources: int | None


class Checking(BaseModel):
    count: int
    delay: Literal["billing", "limit", "monthly"] | None
    resumes_at: datetime | None


class MatchPass(BaseModel):
    started_at: datetime
    finished_at: datetime | None
    total: int
    checked: int
    matches: int


class MatchingStatus(BaseModel):
    matching: bool
    onboarding: OnboardingStatus
    index: IndexRefresh | None
    checking: Checking
    latest_pass: MatchPass | None
    # When the last pass that was not cancelled finished, even while a newer one is still checking.
    updated_at: datetime | None
    new_since_visit: int
    inbox_revision: str


class ScreenOuts(BaseModel):
    """Whether any job ever reached the inbox, and the setting behind most screen-outs among the open jobs checked."""
    ever_matched: bool
    checked: int
    criterion: str | None
    screened_out: int


class CoveredCompany(BaseModel):
    # The entry's identity: send it back to change or remove the entry.
    key: str
    name: str
    state: Literal["covered", "looking", "not_found"]
    open_jobs: int
    inbox_jobs: int


class CompanySettings(BaseModel):
    cover: list[CoveredCompany]
    blocked: list[str]


class LocationCatalog(BaseModel):
    countries: dict[str, str]
    regions: dict[str, str]
    subregions: dict[str, str]


class SavedWorkRole(BaseModel):
    id: str
    title: str = ""
    company: str = ""
    location: str = ""
    period: str = ""
    responsibilities: list[str] = []


class SavedCredential(BaseModel):
    id: str
    name: str = ""
    organization: str = ""
    period: str = ""


class SavedResume(BaseModel):
    filename: str


class SavedProfile(BaseModel):
    facts: list[SavedFact]
    revision: str
    languages: list[str]
    # None where the profile never saved the section, so sending the profile back leaves it unsaved.
    missing_skills: list[str] | None = None
    work_history: list[SavedWorkRole] | None = None
    education: list[SavedCredential] | None = None
    certifications: list[SavedCredential] | None = None
    resume: SavedResume | None = None


class ParsedResume(BaseModel):
    filename: str
    skills: list[str]
    languages: list[str]
    work_history: list[SavedWorkRole]
    education: list[SavedCredential]
    certifications: list[SavedCredential]
    work_source_quotes: dict[str, list[str]]


class ResponseSchema(GenerateJsonSchema):
    def field_is_required(self, field, total):
        return True  # A response always carries every field, with its default where nothing was set.
