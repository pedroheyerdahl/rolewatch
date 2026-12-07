"""Find public evidence tied to the same employer as the job posting."""
import re
from functools import lru_cache
from time import time

from .telemetry import EXA_QUOTA_ERROR, LIFETIME_BUDGET_ERROR, event, failure_reason
from . import exa_client
from .boards import ats_lead
from .boards.application import application_source, application_target
from .boards.common import public_url, registrable_domain
from .config import exa_configured
from .paid_usage import provider_observer
from .web_postings import employer_brand


RESEARCH_RESULT_LIMIT = 8
RESEARCH_TEXT_CHARS = 4500


def linked_employer(text, board_url):
    for value in re.findall(r'https://[^\s()<>"\]]+', text):
        match = ats_lead(value.rstrip(".,;"))
        if match and match[0]["url"] == board_url:
            return True
    return False


@lru_cache(maxsize=256)
def _research(query, official_domain, board_url, company, _day):
    found = exa_client.post("search", {
        "query": query, "type": "auto", "numResults": RESEARCH_RESULT_LIMIT,
        "contents": {"text": {"maxCharacters": RESEARCH_TEXT_CHARS}, "highlights": True},
        **({"includeDomains": [official_domain]} if official_domain else {}),
    }, step="eligibility_research")

    sources = []
    brand = employer_brand(company)
    for page in found["results"][:RESEARCH_RESULT_LIMIT]:
        if not isinstance(page, dict) or not (url := public_url(page.get("url"))):
            continue
        text = page.get("text")
        if not isinstance(text, str) or not (site := registrable_domain(url)):
            continue
        site_brand = site.partition(".")[0].replace("-", "")
        same_brand = (len(brand) >= 3 and site_brand == brand) or (
            len(site_brand) >= 4 and site_brand in brand and linked_employer(text, board_url))
        if site == official_domain or (not official_domain and board_url and same_brand):
            highlights = page.get("highlights")
            excerpts = [item for item in highlights if isinstance(item, str)][:3] if isinstance(highlights, list) else []
            sources.append({"url": url, "text": "\n\n".join(excerpts)[:3000] + "\n\n" + text[:RESEARCH_TEXT_CHARS]})
    return tuple(sources)


def research_available(posting, *, need_remote, need_employer):
    return ((need_remote or need_employer) and exa_configured()
            or need_remote and application_target(posting["url"]) is not None)


def research(posting, residence_country, *, need_remote, need_employer, employer_name=None, work_arrangements=()):
    """Return available sources and the screening issue, if any."""
    url = public_url(posting["url"])
    target = application_target(url) if need_remote else None
    application = application_source(target) if target else None
    if not exa_configured():
        return (application,) if application else (), None
    board = ats_lead(url)
    sources = {application["url"]: application} if application else {}
    official = None
    if posting["key"].startswith("web:") and not board:
        publisher = (posting.get("raw") or {}).get("publisher") or {}
        official = registrable_domain(public_url(publisher.get("homepage")) or url)
    company = (employer_name or posting["company"]).strip()
    if not company or not (official or board):
        return tuple(sources.values()), None
    questions = []
    if need_employer:
        questions.append(f'{company} official company headquarters main office address corporate contact')
    if need_remote:
        modes = " or ".join("on-site" if mode == "onsite" else mode for mode in work_arrangements)
        questions.append(f'{company} careers {posting["title"]} hiring locations in {residence_country} {modes}'.strip())
    issue = None
    day = int(time()) // 86400
    board_url = board[0]["url"] if board else None
    # The observer handles caching for benchmark arms, including requests with different limits.
    research_query = _research if provider_observer.get() is None else _research.__wrapped__
    for query in questions:
        try:
            found = research_query(query, official, board_url, company, day)
        except exa_client.ExaError as error:
            reason = failure_reason(error)
            event("employer_research_unavailable", level="warn", provider="exa", reason=reason)
            if reason in (EXA_QUOTA_ERROR, LIFETIME_BUDGET_ERROR):
                issue = reason
                break
            issue = "employer_research_unavailable"
            continue
        sources.update((source["url"], source) for source in found
                       if not application or source["url"] != application["url"])
    return tuple(sources.values())[:8], issue
