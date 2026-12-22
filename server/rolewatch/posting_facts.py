"""The typed record of what a posting states, with every claim and its source.

The record describes the posting only. It holds nothing about a user, so one record serves every workspace.
"""
from decimal import Decimal
import re
from typing import Annotated, Any, Generic, Literal, TypeVar, get_args

from pydantic import BaseModel, Field, StringConstraints, computed_field, field_validator

from .countries import Country

EmploymentType = Literal["full-time", "part-time", "contract", "temporary", "internship", "volunteer", "other"]
WorkArrangement = Literal["remote", "hybrid", "onsite"]
WORK_ARRANGEMENTS = get_args(WorkArrangement)
# The words that state each work mode, in a description or in a board's location label.
MODE_WORDS = {
    "remote": ("remote", "remotely", "fully remote", "remoto", "remota", "teletrabajo", "teletrabalho", "télétravail",
               "teletravail", "à distance", "a distancia", "home office", "homeoffice", "home-office", "home-based",
               "home based", "homeworking", "work from home", "work-from-home", "work from anywhere", "wfh",
               "telecommute", "telework", "distans", "på distans", "distansarbete", "fjärrarbete", "arbeta hemifrån",
               "jobba hemifrån"),
    "hybrid": ("hybrid", "híbrido", "híbrida", "hibrido", "hibrida", "hybridarbete", "hybridmodell"),
    "onsite": ("onsite", "on-site", "on site", "in-office", "in office", "in the office", "in person", "in-person",
               "presencial", "at our office", "from the office", "på plats", "på kontoret", "på arbetsplatsen"),
}
RESIDENCY_WORDS = ("reside", "resident", "residents", "residing", "residence", "live in", "living in", "based in",
                  "located in")
RoleLevel = Literal["entry", "mid", "senior", "staff_principal"]
PostingLanguage = Annotated[str, StringConstraints(pattern=r"^[a-z]{2}(?:-[a-z]{2})?$")]
FactState = Literal["stated", "unstated", "unread"]
# `unplaced`: the posting names a worksite in words no place rule reads, so where it is was not read, not left unstated.
UnreadCause = Literal["not_run", "deferred", "read_failed", "no_reader", "unplaced"]
# A cause a later stage can still clear outranks a final one when sources differ.
UNREAD_CAUSES = get_args(UnreadCause)
SourceKind = Literal["board_field", "application_form", "description", "research"]
T = TypeVar("T")


class PayRange(BaseModel):
    minimum: Decimal | None = Field(default=None, gt=0)
    maximum: Decimal | None = Field(default=None, gt=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    period: Literal["annual", "monthly", "weekly", "daily", "hourly"] | None = None
    # None when the posting does not say which market the range applies to.
    market: list[Country] | None = None


class WorkOption(BaseModel):
    # None when the board names a location without saying how it is worked.
    mode: WorkArrangement | None = None
    # An unfamiliar arrangement can include remote work, even for a known office.
    mode_unread: bool = Field(default=False, exclude_if=lambda value: not value)
    # A site inferred from a larger label needs the reader to check for another work option.
    inferred_site: bool = Field(default=False, exclude_if=lambda value: not value)
    hiring_area: list[Country] | Literal["anywhere"] | None = None
    # A partial list names places without closing the boundary. A form cannot complete it.
    area_basis: Literal["hiring", "worksite", "partial"] | None = Field(default=None, exclude_if=lambda v: v is None)
    worksites: list[str] = Field(default_factory=list)
    # The countries the worksites are in, when every worksite states its own; None when any does not.
    worksite_countries: list[Country] | None = None
    # A mode stated only in a sentence that also names an amount, which may be a pay tier, or read from a job title:
    # it keeps a posting whose search it fits and is otherwise left out, so it never rules a posting out.
    uncertain: bool = False
    attendance: str | None = None
    # Hours from UTC, inclusive, when the role requires living inside the range.
    located_utc_range: tuple[float, float] | None = None

    @field_validator("located_utc_range")
    @classmethod
    def ordered_range(cls, value):
        if value is not None and value[0] > value[1]:
            raise ValueError("Start the range at its western end")
        return value


# Asking about any of these for a country shows where the role hires.
AUTHORIZATION_KINDS = ("work_authorization", "citizenship", "sponsorship_declined")
# How an onsite_attendance requirement applies, as the form and description readers report it. Only "regular" is
# kept, since only in-person work on a schedule removes a remote option: the rest is no requirement of the role.
AttendanceCadence = Literal["regular", "occasional", "conditional", "informational"]
ATTENDANCE_CADENCE = """Report every statement that asks this role for in-person attendance, wherever it appears, \
and for onsite_attendance give cadence, checking in this order: informational when it is \
asked only to collect information, such as for other positions; conditional when it applies only to some applicants, \
such as those who live near an office or choose an office, or when it is optional or preferred; occasional for \
periodic events, such as work weeks or gatherings a few times a quarter or a month, onboarding, an interview, travel, \
or client visits; otherwise regular, when everyone in this role works in person on a recurring schedule of at least \
one day a week. Give null for every other kind."""


class ApplicationRequirement(BaseModel):
    kind: Literal["work_authorization", "citizenship", "sponsorship_declined", "residency", "relocation",
                  "onsite_attendance"]
    country: Country | None = None


# A claim cites a separate passage its value also comes from after this mark, as a remote option's quote cites the
# residency line that states its hiring area. The quote before the mark is the claim's own statement.
PASSAGE_MARK = "\n…\n"


def matching_posting_quote(quote: str | None, text: str) -> str | None:
    """The quote as the text writes it, ignoring case and the spaces and punctuation between and around its words, or
    None when the text lacks it."""
    quote = (quote or "").strip()
    if not quote:
        return None
    if quote in text:
        return quote
    # A model may copy a hyphen as a space, as `fully remote` for `fully-remote`, or drop a bracket, as
    # `from anywhere.` for `from anywhere).`, which keeps the quote's words.
    separated = r"[\s\-‐–]+".join(re.escape(word) for word in re.split(r"[\s\-‐–]+", quote) if word)
    words = r"\W+".join(map(re.escape, re.findall(r"\w+", quote)))
    match = re.search(separated, text, re.IGNORECASE) or words and re.search(words, text, re.IGNORECASE)
    return match[0] if match else None


def own_quote(quote):
    """The part of a quote that states the claim itself, without the separate passages it also cites."""
    return quote.split(PASSAGE_MARK)[0]


class Claim(BaseModel, Generic[T]):  # noqa: UP046 - type parameters rename the JSON schema the AI steps send
    value: T
    source: SourceKind
    ref: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    # For an application form question, whether the form requires an answer to it.
    required: bool | None = None


class Fact(BaseModel, Generic[T]):  # noqa: UP046
    claims: list[Claim[T]] = Field(default_factory=list)
    # A source that could state this fact was not read. A stated fact keeps it while that source is pending.
    unread_cause: UnreadCause | None = None
    # What a failed read reported with a quote the source lacks. It is no evidence and is never shown. It only tells
    # which exclusions the failed read could overturn.
    unverified: list[Claim[T]] = Field(default_factory=list, exclude_if=lambda value: not value)

    @computed_field
    @property
    def state(self) -> FactState:
        return "stated" if self.claims else "unread" if self.unread_cause else "unstated"


class PostingFacts(BaseModel):
    employer: Fact[str] = Fact()
    language: Fact[PostingLanguage] = Fact()
    employment_types: Fact[EmploymentType] = Fact()
    pay: Fact[PayRange] = Fact()
    work_options: Fact[WorkOption] = Fact()
    application_requirements: Fact[ApplicationRequirement] = Fact()
    local_payroll_only: Fact[bool] = Fact()
    employer_hq_country: Fact[Country] = Fact()
    role_level: Fact[RoleLevel] = Fact()


# The facts a board's own fields can state.
BOARD_FIELDS = ("employer", "language", "employment_types", "pay", "work_options")


def unread_facts(fields, cause: UnreadCause) -> PostingFacts:
    """A record where each of these facts is unread for the same cause."""
    return PostingFacts(**{field: Fact(unread_cause=cause) for field in fields})


def with_location_read(board: PostingFacts, read: PostingFacts | None) -> PostingFacts:
    """The board's facts beside a location read that places the job. The reader read the same labels with the
    description, so once it says where the job is worked, its options replace each offer the label rules could not
    finish reading: one left with words no rule places, as `Remote-Friendly (Travel-Required)`
    split into a remote option at `Friendly (Travel-Required`, or the remote `Virtual, Georgia` beside "a hybrid
    position based in Atlanta". An offer that says how the job is worked, or says it in words the rules don't know,
    needs a read that says how too. An offer the rules read whole stays, as a bare `Remote` does, and so does a
    title's, which names no worksite."""
    options = read.work_options if read is not None else Fact()
    certain = [claim.value for claim in options.claims if not claim.value.uncertain]
    if options.unread_cause or not any(option.hiring_area or option.worksite_countries for option in certain):
        return board
    states_mode = any(option.mode for option in certain)

    def replaced(option):
        unfinished = option.mode_unread or option.worksites and not (option.hiring_area or option.worksite_countries)
        return unfinished and (states_mode or not (option.mode or option.mode_unread))

    kept = [claim for claim in board.work_options.claims if not replaced(claim.value)]
    return board.model_copy(update={"work_options": board.work_options.model_copy(update={"claims": kept})})


def merge(*records: PostingFacts) -> PostingFacts:
    """Keep every claim. A fact stays unread while any source that could state it was not read."""
    merged: dict[str, Any] = {}
    for name in PostingFacts.model_fields:
        facts = [getattr(record, name) for record in records]
        merged[name] = {
            "claims": [claim for fact in facts for claim in fact.claims],
            "unverified": [claim for fact in facts for claim in fact.unverified],
            "unread_cause": min((fact.unread_cause for fact in facts if fact.unread_cause),
                                key=UNREAD_CAUSES.index, default=None),
        }
    return PostingFacts.model_validate(merged)
