"""Read the questions of the exact public application form."""
import json
from functools import lru_cache
from html.parser import HTMLParser
from time import monotonic, time
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, Field

from ..config import replay_providers
from ..paid_usage import check_unpaid_provider_access, observe_provider_call, provider_observer, provider_reply
from ..source_http import build_request, fetch, fetch_json, read_response
from ..telemetry import event
from . import ats_lead

_ASHBY_API = "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting"
_ASHBY_FORM = """query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) {
  jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, jobPostingId: $jobPostingId) {
    id applicationForm { sections { isHidden fieldEntries { field isRequired isHidden } } }
  }
}"""
_MAX_FORM_BYTES = 2_000_000
_GREENHOUSE_HOSTS = {"job-boards.greenhouse.io", "boards.greenhouse.io"}
# No reader for Workday, whose questions appear only after sign-in, or SmartRecruiters, whose form API needs a key.
_APPLICATION_HOSTS = {"jobs.ashbyhq.com", "jobs.lever.co", "jobs.eu.lever.co"} | _GREENHOUSE_HOSTS


def _text(value):
    text = " ".join(value.split()) if isinstance(value, str) else ""
    if not text:
        raise ValueError("A form question or option has no text")
    return text


Text = Annotated[str, BeforeValidator(_text)]


class Question(BaseModel):
    """One question an applicant sees, with the ID of its answer field on the board."""
    id: str = Field(min_length=1)
    label: Text
    required: bool
    options: list[Text]


class Form(BaseModel):
    state: Literal["read", "no_reader", "read_failed"]
    url: str | None = None
    questions: list[Question] = Field(default_factory=list)


class _LeverQuestions(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = []
        self.has_form = False
        self.has_cards = False
        self.has_template = False
        self.incomplete = False

    @property
    def complete(self):
        # A form without custom questions has no card, so nothing but the application form marks the page as read.
        return not self.incomplete and (self.has_template or self.has_form and not self.has_cards)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        name = attrs.get("name") or ""
        self.has_form = self.has_form or tag == "form" and attrs.get("id") == "application-form"
        self.has_cards = self.has_cards or name.startswith("cards[")
        if tag != "input" or not name.endswith("[baseTemplate]"):
            return
        try:
            template = json.loads(attrs.get("value") or "")
        except ValueError:
            self.incomplete = True
            return
        fields = template.get("fields") if isinstance(template, dict) else None
        if not isinstance(fields, list) or not all(isinstance(field, dict) for field in fields):
            self.incomplete = True
            return
        self.has_template = True
        # Lever posts each answer as cards[<card>][field<n>].
        card = name.removesuffix("[baseTemplate]")
        self.fields.extend((f"{card}[field{index}]", field) for index, field in enumerate(fields))


def _form_url(host, slug, job_id):
    if host in _GREENHOUSE_HOSTS:
        return f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}?questions=true"
    suffix = "application" if host == "jobs.ashbyhq.com" else "apply"
    return f"https://{host}/{slug}/{job_id}/{suffix}"


def _has_text(value):
    return isinstance(value, str) and bool(value.strip())


def _questions(fields):
    """Questions from (ID, label, required, options) rows. A row without a string label is not a question. An optional
    question whose label or an option has no text is left out, as screening always did, so it never fails the read or
    hides an option. A required one fails the read."""
    return [Question(id=field_id if isinstance(field_id, str) and field_id else f"questions[{index}]",
                     label=label, required=required is True, options=options)
            for index, (field_id, label, required, options) in enumerate(fields)
            if isinstance(label, str) and (required is True or _has_text(label) and all(map(_has_text, options)))]


def _read(host, slug, job_id):
    check_unpaid_provider_access()
    form_url = _form_url(host, slug, job_id)
    failed = Form(state="read_failed", url=form_url)
    if host in _GREENHOUSE_HOSTS:
        posting = fetch_json(form_url, timeout=8, max_bytes=_MAX_FORM_BYTES)
        questions = posting.get("questions")
        if str(posting.get("id")) != job_id or not isinstance(questions, list):
            return failed
        fields = (
            (next((field.get("name") for field in question.get("fields") or []), None),
             question.get("label"), question.get("required"),
             [option.get("label") for field in question.get("fields") or []
              for option in field.get("values") or []])
            for question in questions
        )
    elif host == "jobs.ashbyhq.com":
        variables = {"organizationHostedJobsPageName": unquote(slug), "jobPostingId": job_id}
        payload = {"operationName": "ApiJobPosting", "variables": variables, "query": _ASHBY_FORM}
        response = json.loads(read_response(build_request(_ASHBY_API, "application/json", payload), 8,
                                            max_bytes=_MAX_FORM_BYTES))
        if response.get("errors"):
            return failed
        posting = (response.get("data") or {}).get("jobPosting") or {}
        sections = (posting.get("applicationForm") or {}).get("sections")
        if posting.get("id") != job_id or not isinstance(sections, list):
            return failed
        fields = (
            (field.get("path"), field.get("title"), entry.get("isRequired"),
             [option.get("label") for option in (field.get("selectableValues") or []) if isinstance(option, dict)])
            for section in sections if not section.get("isHidden")
            for entry in section.get("fieldEntries") or [] if not entry.get("isHidden")
            if isinstance((field := entry.get("field")), dict) and not field.get("isPrivate") and not field.get("isDeactivated")
        )
    else:
        parser = _LeverQuestions()
        parser.feed(fetch(form_url, "text/html", timeout=8,
                          max_bytes=_MAX_FORM_BYTES).decode("utf-8", errors="replace"))
        if not parser.complete:
            return failed
        fields = ((field_id, field.get("text"), field.get("required"),
                   [option.get("text") for option in field.get("options") or [] if isinstance(option, dict)])
                  for field_id, field in parser.fields)
    try:
        return Form(state="read", url=form_url, questions=_questions(fields))
    except ValueError:
        # A required question without text is a form that cannot be read. Returning it, not raising, caches it for the day.
        return failed


@lru_cache(maxsize=256)
def _cached_read(host, slug, job_id, _day):
    return _read(host, slug, job_id)


def _target(url):
    lead = ats_lead(url)
    if not lead or (host := urlsplit(url).hostname) not in _APPLICATION_HOSTS:
        return None
    board, requisition = lead
    try:
        job_id = str(int(requisition)) if host in _GREENHOUSE_HOSTS else str(UUID(requisition))
    except ValueError:
        return None
    return host, board["name"], job_id


def _observed_read(target, step, request_format, reply):
    """Read a form at most once a day, observed as a free ats_form call so evaluations record and replay it."""
    host, slug, job_id = target
    observer = provider_observer.get()

    def read():
        try:
            form = _read(*target) if observer else _cached_read(*target, int(time()) // 86400)
        except (OSError, ValueError, TypeError, AttributeError):
            form = Form(state="read_failed", url=_form_url(host, slug, job_id))
        return reply(form)

    if observer is None:
        return read()

    def observe():
        started = monotonic()
        return provider_reply(read(), started, dollars=0)

    return observe_provider_call(
        "ats_form", step, {"host": host, "board": slug, "job": job_id, "format": request_format}, 0, observe,
    )["parsed"]


def read_form(url) -> Form:
    """Read the questions of a posting's public application form, or say why it was not read."""
    target = _target(url)
    if target is None:
        form = Form(state="no_reader")
    else:
        form = Form.model_validate(_observed_read(target, "application_requirements", "form_questions",
                                                  lambda form: form.model_dump(mode="json")))
    if form.state != "read":
        event("application_form_unread", level="warn" if form.state == "read_failed" else "info",
              host=urlsplit(url).hostname, cause=form.state)
    return form


# Screening reads the required questions as text until block 7 replaces it with read_form.


def _form_questions(questions):
    entries = {}
    for question in questions:
        if not question.required:
            continue
        if len(question.label) > 500:
            return None
        choices = question.options
        entries[f"{question.label}\nRequired. Options: {' | '.join(choices)}" if choices
                else f"{question.label}\nRequired."] = None
    excerpt = "\n\n".join(entries)
    return excerpt if len(excerpt) <= 4500 else None


def _application_text(form):
    text = _form_questions(form.questions) if form.state == "read" else None
    if text is None:
        return {"url": form.url, "text": "The required hiring questions could not be read completely.",
                "kind": "incomplete_application_form"}
    if text:
        return {"url": form.url, "text": text, "kind": "application_form"}


def application_target(url):
    recorded = replay_providers.get()
    if recorded is not None and "ats_form" not in recorded:
        return None
    return _target(url)


def application_source(target):
    return _observed_read(target, "eligibility_research", "complete_required_form", _application_text)
