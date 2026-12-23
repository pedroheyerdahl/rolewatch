"""Read the questions of the exact public application form."""
import json
from functools import lru_cache
from html.parser import HTMLParser
from time import monotonic, time
from typing import Annotated, Literal
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, Field

from ..paid_usage import check_provider_access, observe_provider_call, provider_observer, provider_reply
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
_WORKABLE = "apply.workable.com"
# No reader for Workday, whose questions appear only after sign-in, or SmartRecruiters, whose form API needs a key.
_APPLICATION_HOSTS = {"jobs.ashbyhq.com", "jobs.lever.co", "jobs.eu.lever.co", _WORKABLE} | _GREENHOUSE_HOSTS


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
    # A closed posting's board no longer has the form: like a board without a reader, it will never be read,
    # which is an answer and not an outage.
    state: Literal["read", "no_reader", "read_failed"]
    url: str | None = None
    questions: list[Question] = Field(default_factory=list)
    # Where the employer says the job is worked, on a board whose feed leaves it out.
    workplace: str | None = None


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
    if host == _WORKABLE:
        return f"https://{host}/api/v1/jobs/{job_id}/form"
    suffix = "application" if host == "jobs.ashbyhq.com" else "apply"
    return f"https://{host}/{slug}/{job_id}/{suffix}"


def _has_text(value):
    return isinstance(value, str) and bool(value.strip())


def _questions(fields):
    """Questions from (ID, label, required, options) rows. A row without a string label is not a question. An optional
    question whose label or an option has no text is left out, so it never fails the read or hides an option. A required one fails the read."""
    return [Question(id=field_id if isinstance(field_id, str) and field_id else f"questions[{index}]",
                     label=label, required=required is True, options=options)
            for index, (field_id, label, required, options) in enumerate(fields)
            if isinstance(label, str) and (required is True or _has_text(label) and all(map(_has_text, options)))]


def _read(host, slug, job_id):
    check_provider_access()
    form_url = _form_url(host, slug, job_id)
    failed = Form(state="read_failed", url=form_url)
    workplace = None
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
    elif host == _WORKABLE:
        sections = fetch_json(form_url, timeout=8, max_bytes=_MAX_FORM_BYTES)
        opening = fetch_json(f"https://{host}/api/v2/accounts/{slug}/jobs/{job_id}", timeout=8, max_bytes=_MAX_FORM_BYTES)
        workplace = opening["workplace"]
        fields = (
            (field.get("id"), field.get("label"), field.get("required"),
             [option.get("value") for option in field.get("options") or []])
            for section in sections for field in section["fields"]
        )
    elif host == "jobs.ashbyhq.com":
        variables = {"organizationHostedJobsPageName": unquote(slug), "jobPostingId": job_id}
        payload = {"operationName": "ApiJobPosting", "variables": variables, "query": _ASHBY_FORM}
        response = json.loads(read_response(build_request(_ASHBY_API, "application/json", payload), 8,
                                            max_bytes=_MAX_FORM_BYTES))
        if response.get("errors"):
            return failed
        data = response.get("data")
        if not isinstance(data, dict) or "jobPosting" not in data:
            return failed
        if (posting := data["jobPosting"]) is None:
            return Form(state="no_reader", url=form_url)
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
        return Form(state="read", url=form_url, questions=_questions(fields), workplace=workplace)
    except ValueError:
        # A required question without text is a form that cannot be read. Returning it, not raising, caches it for the day.
        return failed


@lru_cache(maxsize=256)
def _cached_read(host, slug, job_id, _day):
    return _read(host, slug, job_id)


def application_page(posting):
    """The page a posting is applied to on. Workable's own links leave out the account its public API needs."""
    kind, _, board, job_id = (posting.get("key", "").split(":") + [""] * 3)[:4]
    if kind == "workable":
        return f"https://{_WORKABLE}/{board}/j/{job_id}"
    return posting.get("application_url") or posting["url"]


def form_target(url):
    """The board and posting identifiers for a supported public form."""
    lead = ats_lead(url)
    if not lead or (host := urlsplit(url).hostname) not in _APPLICATION_HOSTS:
        return None
    board, requisition = lead
    try:
        job_id = (str(int(requisition)) if host in _GREENHOUSE_HOSTS else requisition.upper() if host == _WORKABLE
                  else str(UUID(requisition)))
    except ValueError:
        return None
    return host, board["name"], job_id


def _observed_read(target) -> Form:
    """Read a form at most once a day, observed as a free ats_form call so evaluations record and replay it."""
    host, slug, job_id = target
    observer = provider_observer.get()

    def read():
        try:
            return _read(*target) if observer else _cached_read(*target, int(time()) // 86400)
        except HTTPError as error:
            # Greenhouse, Lever and Workable address the posting itself, so "not found" means it closed. Ashby's
            # endpoint is shared by all postings and says a posting closed only with a null jobPosting.
            closed = error.code in (404, 410) and host != "jobs.ashbyhq.com"
            return Form(state="no_reader" if closed else "read_failed", url=_form_url(host, slug, job_id))
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            return Form(state="read_failed", url=_form_url(host, slug, job_id))

    if observer is None:
        return read()

    def observe():
        started = monotonic()
        return provider_reply(read().model_dump(mode="json"), started, dollars=0)

    return Form.model_validate(observe_provider_call(
        "ats_form", "application_requirements",
        {"host": host, "board": slug, "job": job_id, "format": "form_questions"}, 0, observe,
    )["parsed"])


def read_form(url) -> Form:
    """Read the questions of a posting's public application form, or say why it was not read."""
    target = form_target(url)
    form = Form(state="no_reader") if target is None else _observed_read(target)
    if form.state != "read":
        event("application_form_unread", level="warn" if form.state == "read_failed" else "info",
              host=urlsplit(url).hostname, cause=form.state)
    return form
