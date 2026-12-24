"""Turn the questions of one application form into requirement facts.

The step sees the form's questions and nothing else: no description, no settings, no user.
"""
from typing import Literal

from pydantic import BaseModel

from .boards.application import Form, Question
from .config import OPENAI_MODEL
from .content_hash import digest
from .countries import country_code
from .paid_usage import invoke_openai, structured_model
from .posting_facts import (ATTENDANCE_CADENCE, AUTHORIZATION_KINDS, ApplicationRequirement, AttendanceCadence, Claim,
                            Fact, PostingFacts)

MODEL = OPENAI_MODEL
STEP = "application_requirements"
# The step's one engine, a model call. A second engine adds a mapping from this name to its function.
ENGINE = "luna"
RequirementKind = ApplicationRequirement.model_fields["kind"].annotation
# A named visa type identifies its country. The reply names visa types only from this table, or "other".
VISA_COUNTRIES = {
    "H-1B": "US", "H-1B1": "US", "E-3": "US", "TN": "US", "L-1": "US", "O-1": "US", "OPT": "US", "STEM OPT": "US",
    "CPT": "US", "Green Card": "US", "Tier 2": "GB", "Skilled Worker": "GB", "Subclass 482": "AU", "TSS": "AU",
}
# A question offering more countries than this lists them all.
CLOSED_LIST_COUNTRIES = 60
VisaType = Literal[(*VISA_COUNTRIES, "other")]

PROMPT = f"""You read the questions of one job application form. For each question, list the requirements it states \
about the applicant. Return every question by its id, with an empty list when it states none.

Requirement kinds:
- work_authorization: the right to work in a country, including any question about needing visa sponsorship, a \
work permit, or an immigration status such as H-1B or OPT.
- citizenship: being a citizen of a country, asked as a condition of the role, such as for a security clearance. A \
question that lists citizenship as one of several statuses that allow work, such as citizen, permanent resident, \
or visa holder, is work_authorization.
- sponsorship_declined: the form states that the employer will not sponsor a visa.
- residency: living in a country or area.
- relocation: moving to the role's location.
- onsite_attendance: working from an office, a site, or the listed location. Visiting or working at client, \
customer, or partner sites, and travel, are not attendance.

One question can state several requirements, such as being able to work at the listed location or relocate to it. \
A question that only collects information, such as the applicant's name, links, motivation, salary expectation, \
how they heard of the role, or which office they prefer, states none. A question that screens out applicants tied \
to listed countries, such as for sanctions or export controls, states none, and so do its follow-up questions. \
Whether the form requires an answer does not matter. Asking which country the applicant lives in or will work from \
is residency with stated false and no countries, since code reads its options.

For each requirement:
- countries: the two-letter ISO code of each country this question or its options name for this requirement, empty \
when it names none. A city or region names no country, so a question that names a region too, such as "the Americas \
(US, Canada, LATAM)", accepts applicants from elsewhere. Never infer a country from anything else, such as another \
question or a visa type.
- elsewhere: true only when the question's own words accept an applicant from another place instead of the \
countries it names, such as "or an equivalent time zone", names a region, such as "the US, Canada or LATAM", or \
names countries only as examples of a time zone, such as "UTC+1 (Spain hours)". False for any other question, \
including every question about a visa, sponsorship, or immigration status that has no such wording.
- visas: each visa type or immigration status the question names, as its own entry, using "other" for one not in \
the allowed values. Empty when it names none.
- alternatives: the entries of the question's options, copied exactly, that name a way to apply without meeting the \
requirement, such as another country, remote work, another office, or not applicable. Never quote the question \
text. A plain No or a refusal is not an alternative. Empty when the question has no options or none is an \
alternative.
- stated: true when the question text names this requirement as a condition or asks whether the applicant meets \
it. False when the text only asks for information from which a requirement might be guessed.
- {ATTENDANCE_CADENCE}"""


class FormRequirement(BaseModel):
    kind: RequirementKind
    countries: list[str]
    elsewhere: bool
    visas: list[VisaType]
    alternatives: list[str]
    stated: bool
    cadence: AttendanceCadence | None


class QuestionRequirements(BaseModel):
    id: str
    requirements: list[FormRequirement]


class FormRequirements(BaseModel):
    questions: list[QuestionRequirements]


def _classify(questions: list[Question]) -> FormRequirements:
    payload = {"questions": [{"id": question.id, "label": question.label, "options": question.options}
                             for question in questions]}
    model = structured_model(MODEL, FormRequirements, PROMPT)
    reply = invoke_openai(model, PROMPT, payload, step=STEP)
    if reply is None:
        raise ValueError("The application requirements reply was empty")
    return reply


def _countries(requirement):
    """The countries the requirement applies to, or [None] when it names none or accepts places beyond them. The right
    to work, or living, in any one of several named countries is enough, so each is its own requirement and
    `eligibility` takes them as alternatives. Any other requirement of several countries narrows to none. Only a
    question that names no country and accepts nothing beyond it takes the one country its visa types share."""
    codes = set()
    for name in requirement.countries:
        if not (code := country_code(name)):
            raise ValueError(f"Unknown country {name!r} in the application requirements reply")
        codes.add(code)
    if not codes:
        codes = {VISA_COUNTRIES.get(visa) for visa in requirement.visas}
        return [None] if requirement.elsewhere or len(codes) != 1 else list(codes)
    several = len(codes) > 1 and (requirement.alternatives or requirement.kind not in ("work_authorization", "residency"))
    return [None] if requirement.elsewhere or several else sorted(codes)


def _offered(question):
    """The countries a question about where the applicant lives can be answered with, or none when an answer fits no
    country, such as "Other" or the code of a US state, or the list is every country."""
    codes = {country_code(option, allow_iso_code=False) for option in question.options}
    return [] if None in codes or len(codes) > CLOSED_LIST_COUNTRIES else sorted(codes)


def _kept(requirement):
    """Code decides which stated requirements are real, from its alternatives, whether the question states it, and for
    attendance whether it is regular."""
    if requirement.kind in AUTHORIZATION_KINDS:
        return True
    regular = requirement.kind != "onsite_attendance" or requirement.cadence == "regular"
    return requirement.stated and not requirement.alternatives and regular


def requirements(questions: list[Question]) -> dict[str, list[ApplicationRequirement]]:
    """Requirements by question ID. A reply that does not cover each question once, or cites an option the question
    lacks, is invalid and raises so the caller retries."""
    reply = _classify(questions)
    by_id = {question.id: question for question in questions}
    answered = [item.id for item in reply.questions]
    if sorted(answered) != sorted(by_id):
        raise ValueError("The application requirements reply does not cover each question once")
    found = {}
    for item in reply.questions:
        question = by_id[item.id]
        kept = {}
        for requirement in item.requirements:
            if any(" ".join(option.split()) not in question.options for option in requirement.alternatives):
                raise ValueError("The application requirements reply cites an option the question lacks")
            countries = _countries(requirement) if _kept(requirement) else (
                _offered(question) if requirement.kind == "residency" and not requirement.stated else [])
            for country in countries:
                kept[(requirement.kind, country)] = ApplicationRequirement(kind=requirement.kind, country=country)
        found[item.id] = list(kept.values())
    return found


def read_key(form: Form) -> str:
    """What the step reads: the form's questions. Forms with the same questions share one saved read."""
    return digest([question.model_dump() for question in form.questions])


def workplace_facts(form: Form) -> PostingFacts:
    """An employer that marks the opening on-site on its own page requires attendance, whatever its ad says."""
    claims = [Claim[ApplicationRequirement](value=ApplicationRequirement(kind="onsite_attendance"),
                                            source="application_form", ref="workplace", quote=form.workplace)
              ] if form.workplace == "on_site" else []
    return PostingFacts(application_requirements=Fact[ApplicationRequirement](claims=claims))


def application_facts(form: Form) -> PostingFacts:
    """The application requirement facts of one form. A failed classification call raises."""
    if form.state != "read":
        return PostingFacts(application_requirements=Fact(unread_cause=form.state))
    found = requirements(form.questions) if form.questions else {}
    claims = [Claim[ApplicationRequirement](value=value, source="application_form", ref=question.id,
                                            quote=question.label, required=question.required)
              for question in form.questions for value in found.get(question.id, ())]
    return PostingFacts(application_requirements=Fact[ApplicationRequirement](claims=claims))
