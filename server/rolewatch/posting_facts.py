"""The typed record of what a posting states, with every claim and its source.

The record describes the posting only. It holds nothing about a user, so one record serves every workspace.
"""
from decimal import Decimal
from typing import Annotated, Any, Generic, Literal, TypeVar, get_args

from pydantic import AfterValidator, BaseModel, Field, computed_field, field_validator

from .countries import COUNTRIES
from .criteria import EmploymentType, PostingLanguage, RoleLevel, WorkArrangement


def known_country(code: str) -> str:
    if code not in COUNTRIES["names"]:
        raise ValueError("Use a two-letter country code")
    return code


Country = Annotated[str, AfterValidator(known_country)]
FactState = Literal["stated", "unstated", "unread"]
UnreadCause = Literal["not_run", "deferred", "read_failed", "no_reader"]
# A cause a later stage can still clear outranks a final one when sources differ.
UNREAD_CAUSES = get_args(UnreadCause)
SourceKind = Literal["board_field", "application_form", "description", "research"]
T = TypeVar("T")


class Statement(BaseModel):
    text: str = Field(min_length=1)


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
    hiring_area: list[Country] | Literal["anywhere"] | None = None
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


class ApplicationRequirement(BaseModel):
    kind: Literal["work_authorization", "citizenship", "sponsorship_declined", "residency", "relocation",
                  "onsite_attendance"]
    country: Country | None = None


# A claim cites a separate passage its value also comes from after this mark, as a remote option's quote cites the
# residency line that states its hiring area. The quote before the mark is the claim's own statement.
PASSAGE_MARK = "\n…\n"


def own_quote(quote):
    """The part of a quote that states the claim itself, without the separate passages it also cites."""
    return quote.split(PASSAGE_MARK)[0]


class Claim(BaseModel, Generic[T]):
    value: T
    source: SourceKind
    ref: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    # For an application form question, whether the form requires an answer to it.
    required: bool | None = None


class Fact(BaseModel, Generic[T]):
    claims: list[Claim[T]] = Field(default_factory=list)
    # A source that could state this fact was not read. A stated fact keeps it while that source is pending.
    unread_cause: UnreadCause | None = None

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
    required_languages: Fact[Statement] = Fact()
    role_level: Fact[RoleLevel] = Fact()
    mandatory_duties: Fact[Statement] = Fact()
    required_skills: Fact[Statement] = Fact()
    preferred_skills: Fact[Statement] = Fact()
    primary_work: Fact[Statement] = Fact()


def merge(*records: PostingFacts) -> PostingFacts:
    """Keep every claim. A fact stays unread while any source that could state it was not read."""
    merged: dict[str, Any] = {}
    for name in PostingFacts.model_fields:
        facts = [getattr(record, name) for record in records]
        merged[name] = {
            "claims": [claim for fact in facts for claim in fact.claims],
            "unread_cause": min((fact.unread_cause for fact in facts if fact.unread_cause),
                                key=UNREAD_CAUSES.index, default=None),
        }
    return PostingFacts.model_validate(merged)
