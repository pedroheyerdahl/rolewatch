"""Read hiring questions from the exact public application form."""
import json
from functools import lru_cache
from html.parser import HTMLParser
from time import monotonic, time
from urllib.parse import unquote, urlsplit
from uuid import UUID

from ..config import replay_providers
from ..paid_usage import check_unpaid_provider_access, observe_provider_call, provider_observer, provider_reply
from ..source_http import build_request, fetch, fetch_json, read_response
from . import ats_lead

_ASHBY_API = "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting"
_ASHBY_FORM = """query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) {
  jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, jobPostingId: $jobPostingId) {
    id applicationForm { sections { isHidden fieldEntries { field isRequired isHidden } } }
  }
}"""
_MAX_FORM_BYTES = 2_000_000
_GREENHOUSE_HOSTS = {"job-boards.greenhouse.io", "boards.greenhouse.io"}
_APPLICATION_HOSTS = {"jobs.ashbyhq.com", "jobs.lever.co", "jobs.eu.lever.co"} | _GREENHOUSE_HOSTS
READ_ERRORS = (OSError, ValueError, TypeError, AttributeError)


class _LeverQuestions(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = []
        self.has_template = False
        self.incomplete = False

    def handle_starttag(self, tag, attrs):
        if tag != "input":
            return
        attrs = dict(attrs)
        if not (attrs.get("name") or "").endswith("[baseTemplate]"):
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
        self.fields.extend(fields)


def _form_questions(fields):
    questions = {}
    for question, required, options in fields:
        if required is not True or not isinstance(question, str):
            continue
        text = " ".join(question.split())
        if not text or len(text) > 500 or any(not isinstance(option, str) or not option.strip() for option in options):
            return None
        choices = [" ".join(option.split()) for option in options]
        entry = f"{text}\nRequired. Options: {' | '.join(choices)}" if choices else f"{text}\nRequired."
        questions[entry] = None
    excerpt = "\n\n".join(questions)
    return excerpt if len(excerpt) <= 4500 else None


def _form_url(host, slug, job_id):
    if host in _GREENHOUSE_HOSTS:
        return f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}?questions=true"
    suffix = "application" if host == "jobs.ashbyhq.com" else "apply"
    return f"https://{host}/{slug}/{job_id}/{suffix}"


def _incomplete_form(url):
    return {"url": url, "text": "The required hiring questions could not be read completely.",
            "kind": "incomplete_application_form"}


def _form_fields(host, slug, job_id):
    """Every visible question on the form as (text, required, options), or None when the form is incomplete."""
    form_url = _form_url(host, slug, job_id)
    if host in _GREENHOUSE_HOSTS:
        posting = fetch_json(form_url, timeout=8, max_bytes=_MAX_FORM_BYTES)
        questions = posting.get("questions")
        if str(posting.get("id")) != job_id or not isinstance(questions, list):
            return None
        return [
            (question.get("label"), question.get("required"),
             [option.get("label") for field in question.get("fields") or []
              for option in field.get("values") or []])
            for question in questions
        ]
    elif host == "jobs.ashbyhq.com":
        variables = {"organizationHostedJobsPageName": unquote(slug), "jobPostingId": job_id}
        payload = {"operationName": "ApiJobPosting", "variables": variables, "query": _ASHBY_FORM}
        response = json.loads(read_response(build_request(_ASHBY_API, "application/json", payload), 8,
                                            max_bytes=_MAX_FORM_BYTES))
        if response.get("errors"):
            return None
        posting = (response.get("data") or {}).get("jobPosting") or {}
        sections = (posting.get("applicationForm") or {}).get("sections")
        if posting.get("id") != job_id or not isinstance(sections, list):
            return None
        return [
            (field.get("title"), entry.get("isRequired"),
             [option.get("label") for option in (field.get("selectableValues") or []) if isinstance(option, dict)])
            for section in sections if not section.get("isHidden")
            for entry in section.get("fieldEntries") or [] if not entry.get("isHidden")
            if isinstance((field := entry.get("field")), dict) and not field.get("isPrivate") and not field.get("isDeactivated")
        ]
    parser = _LeverQuestions()
    parser.feed(fetch(form_url, "text/html", timeout=8,
                      max_bytes=_MAX_FORM_BYTES).decode("utf-8", errors="replace"))
    if not parser.has_template or parser.incomplete:
        return None
    return [(field.get("text"), field.get("required"),
             [option.get("text") for option in field.get("options") or [] if isinstance(option, dict)])
            for field in parser.fields]


@lru_cache(maxsize=256)
def _application_source(host, slug, job_id, _day):
    check_unpaid_provider_access()
    fields = _form_fields(host, slug, job_id)
    text = None if fields is None else _form_questions(fields)
    form_url = _form_url(host, slug, job_id)
    if text is None:
        return _incomplete_form(form_url)
    if text:
        return {"url": form_url, "text": text, "kind": "application_form"}


def application_target(url):
    recorded = replay_providers.get()
    if recorded is not None and "ats_form" not in recorded:
        return None
    lead = ats_lead(url)
    if not lead or (host := urlsplit(url).hostname) not in _APPLICATION_HOSTS:
        return None
    board, requisition = lead
    try:
        job_id = str(int(requisition)) if host in _GREENHOUSE_HOSTS else str(UUID(requisition))
    except ValueError:
        return None
    return host, board["name"], job_id


def application_questions(target):
    """The form URL and every visible question, optional ones included, or None when the form cannot be read whole.

    Screening reads only the required questions, through application_source. Labeling form facts needs the optional
    ones too.
    """
    check_unpaid_provider_access()
    try:
        fields = _form_fields(*target)
    except READ_ERRORS:
        fields = None
    questions = None if fields is None else [
        {"text": " ".join(text.split()), "required": required is True,
         "options": [" ".join(option.split()) for option in options if isinstance(option, str)]}
        for text, required, options in fields if isinstance(text, str) and text.strip()]
    return _form_url(*target), questions


def application_source(target):
    host, slug, job_id = target
    args = (*target, int(time()) // 86400)
    observer = provider_observer.get()

    def read_form():
        try:
            read = _application_source.__wrapped__ if observer else _application_source
            return read(*args)
        except READ_ERRORS:
            return _incomplete_form(_form_url(host, slug, job_id))

    if observer is None:
        return read_form()

    def observe():
        started = monotonic()
        return provider_reply(read_form(), started, dollars=0)

    return observe_provider_call(
        "ats_form", "eligibility_research",
        {"host": host, "board": slug, "job": job_id, "format": "complete_required_form"}, 0, observe,
    )["parsed"]
