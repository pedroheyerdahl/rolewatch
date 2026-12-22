"""What the workspace, sign-in, admin and preview routes return. The web's types are generated from these (web/lib/api-types.ts), so a shape
changes here first. Text a person reads is sent as codes and data, and the web words it in their language."""
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic.json_schema import GenerateJsonSchema

from .application_stats import OUTCOMES, STAGE_GROUPS
from .index_store import CRAWL_SCOPES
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


class JobPay(BaseModel):
    minimum: float | None
    maximum: float | None
    currency: str
    period: Literal["annual", "monthly", "weekly", "daily", "hourly"] | None


class JobRow(BaseModel):
    id: str
    title: str
    company: str
    work_location: WorkLocation
    # The published pay as text, for the details.
    salary: str | None
    # The range screening read from it, for the list. None for pay without one.
    pay: JobPay | None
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


class SessionAdmission(BaseModel):
    ok: bool
    # A sign-in that just created the account where anyone can sign up.
    open_signup_completed: bool


class SessionAccess(BaseModel):
    is_admin: bool


class ProductFeedbackEntry(BaseModel):
    id: int
    message: str
    received_at: datetime


class ProductFeedbackPage(BaseModel):
    entries: list[ProductFeedbackEntry]
    next_before: int | None
    new_count: int


class ProductFeedbackCount(BaseModel):
    new_count: int


class AdminAction(BaseModel):
    blocked: bool
    admin_subject: str
    reason: str
    recorded_at: datetime


class AdminWorkspace(BaseModel):
    id: UUID
    auth_subject: str
    email: str | None
    invite_source: str | None
    joined_at: datetime | None
    last_activity_at: datetime | None
    blocked_at: datetime | None
    is_self: bool
    last_admin_action: AdminAction | None
    matches: int
    opened_posts: int
    applications: int
    skipped: int
    openai_calls: int
    input_tokens: int
    output_tokens: int
    openai_estimated_dollars: float | None
    exa_calls: int
    exa_estimated_dollars: float | None


class PendingInvitation(BaseModel):
    email: str
    approved_at: datetime | None
    email_sent_at: datetime | None
    source: str | None


class InviteRequest(BaseModel):
    email: str
    requested_at: datetime
    source: str | None


class AdminSpend(BaseModel):
    today: float
    ceiling: float
    background: float
    background_ceiling: float


class AdminOverview(BaseModel):
    workspaces: list[AdminWorkspace]
    invite_requests: list[InviteRequest]
    invite_only: bool
    occupied_seats: int
    workspace_limit: int | None
    invitations: list[PendingInvitation]
    spend: AdminSpend


class IndexSummary(BaseModel):
    active_sources: int
    paused_sources: int
    open_openings: int
    new_on_last_crawl: int


class CrawlFailure(BaseModel):
    error: str
    sources: int


class Crawl(BaseModel):
    id: int
    scope: Literal[CRAWL_SCOPES]
    state: Literal["queued", "running", "complete", "failed"]
    started_at: datetime | None
    finished_at: datetime | None
    # Whether the crawl was asked to read only some sources.
    subset: bool
    left_unread: int | None
    read: int
    failed: int
    new_openings: int
    closed: int
    failures: list[CrawlFailure]


class CrawlHistory(BaseModel):
    index: IndexSummary
    crawls: list[Crawl]


class MatchRunIssue(BaseModel):
    name: str
    error: str | None
    category: str


class MatchRun(BaseModel):
    id: UUID
    workspace_id: UUID
    email: str | None
    kind: Literal["search", "rescreen"]
    state: Literal["queued", "running", "screening", "complete", "partial", "error", "cancelled"]
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    total: int
    checked: int
    matches: int
    # Checks a budget holds back, when they resume and why.
    waiting: int
    resumes_at: datetime | None
    wait_reasons: list[str]
    issues: list[MatchRunIssue]


class MatchHistory(BaseModel):
    match_runs: list[MatchRun]


class Invitation(BaseModel):
    email: str
    status: Literal["ready", "waiting_for_capacity", "blocked", "already_joined", "already_used"]
    # Only when the approval asked for an email: whether it was sent.
    email_sent: bool | None = None
    # Only for `blocked`: the account to unblock.
    workspace_id: UUID | None = None


class InvitationCanceled(BaseModel):
    canceled: bool


class InviteRequestDeclined(BaseModel):
    declined: bool


class OutcomeCount(BaseModel):
    label: Literal[OUTCOMES]
    count: int


class StageFlow(BaseModel):
    stage: Literal[STAGE_GROUPS]
    # One count per outcome, in the order of `outcomes`.
    counts: list[int]


class DayCount(BaseModel):
    date: date
    count: int


class ApplicationReport(BaseModel):
    applications: int
    undated: int
    interview_or_later: int
    offers: int
    outcomes: list[OutcomeCount]
    flow: list[StageFlow]
    volume: list[DayCount]


class SkillExample(BaseModel):
    id: str
    title: str
    company: str
    quote: str


class ComparedSkill(BaseModel):
    id: str
    name: str
    fit: Literal["documented", "partial", "missing"]
    postings: int
    suggestion: str | None
    profile_evidence: list[str]
    examples: list[SkillExample]


class SkillGroup(BaseModel):
    applications: int
    available: int
    analyzed: int
    skills: list[ComparedSkill]


class RoleSkills(SkillGroup):
    id: str
    title: str


class SkillReport(BaseModel):
    has_profile: bool
    model_available: bool
    all: SkillGroup
    roles: list[RoleSkills]


class SkillAnalysis(BaseModel):
    saved: int
    more: bool
    analysis_error: str | None = None


class GuestPreviewOptions(BaseModel):
    countries: dict[str, str]
    title_limit: int
    focus_limit: int


class GuestPreviewStatus(BaseModel):
    revision: UUID | None


class GuestResume(BaseModel):
    preview_id: UUID
    titles: list[str]
    skills: list[str]
    resume_revision: UUID


class GuestWorkLocation(BaseModel):
    arrangement: Arrangement
    places: list[str]


class GuestMatch(BaseModel):
    title: str
    company: str
    location: str | None
    work_location: GuestWorkLocation | None
    salary: str | None
    needs_review: bool
    # Set together, when the ranking tied the role to the visitor's answers with a quote from the posting.
    relationship: Literal["target", "adjacent"] | None = None
    fit_reason: str | None = None


class GuestPreviewResult(BaseModel):
    preview_id: UUID
    revision: UUID
    matches: list[GuestMatch]


class GuestPreviewClaim(BaseModel):
    claimed: bool
    status: Literal["claimed", "stale", "existing_profile"]


class ResponseSchema(GenerateJsonSchema):
    def field_is_required(self, field, total):
        return True  # A response always carries every field, with its default where nothing was set.
