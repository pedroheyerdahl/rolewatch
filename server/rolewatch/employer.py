"""Find public evidence tied to the same employer as the job posting."""
import re
from functools import lru_cache
from time import time
from urllib.parse import urlsplit

from .telemetry import EXA_QUOTA_ERROR, LIFETIME_BUDGET_ERROR, event, failure_reason
from . import exa_client
from .boards import ats_lead
from .boards.common import public_url, registrable_domain
from .paid_usage import provider_observer
from .web_postings import employer_brand


RESEARCH_RESULT_LIMIT = 8
RESEARCH_TEXT_CHARS = 4500


def words(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def linked_employer(text, board_url):
    for value in re.findall(r'https://[^\s()<>"\]]+', text):
        match = ats_lead(value.rstrip(".,;"))
        if match and match[0]["url"] == board_url:
            return True
    return False


def matching_wellfound_job(url, page, brand, listing):
    if not listing or registrable_domain(url) != "wellfound.com" or not urlsplit(url).path.startswith("/jobs/"):
        return False
    title, excerpt = listing
    text = page["text"]
    page_title = words(str(page.get("title") or ""))
    return ((page_title == title or page_title.startswith(f"{title} at "))
            and excerpt in words(text)
            and any((domain := registrable_domain(public_url(link.rstrip(".,;"))))
                    and domain.partition(".")[0].replace("-", "") == brand
                    for link in re.findall(r'https://[^\s()<>"\]]+', text)))


@lru_cache(maxsize=256)
def _research(query, official_domain, board_url, company, _day, listing=None):
    found = exa_client.post("search", {
        "query": query, "type": "auto", "numResults": RESEARCH_RESULT_LIMIT,
        "contents": {"text": {"maxCharacters": RESEARCH_TEXT_CHARS}, "highlights": True},
        **({"includeDomains": [official_domain, *(["wellfound.com"] if listing else [])]} if official_domain else {}),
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
        if (site == official_domain or (not official_domain and board_url and same_brand)
                or matching_wellfound_job(url, page, brand, listing)):
            highlights = page.get("highlights")
            excerpts = [item for item in highlights if isinstance(item, str)][:3] if isinstance(highlights, list) else []
            sources.append({"url": url, "text": "\n\n".join(excerpts)[:3000] + "\n\n" + text[:RESEARCH_TEXT_CHARS]})
    return tuple(sources)


def research(posting, residence_country, *, need_remote, need_employer, employer_name=None, work_arrangements=()):
    """Return available sources and the screening issue, if any."""
    url = public_url(posting["url"])
    board = ats_lead(url)
    official = None
    if posting["key"].startswith("web:") and not board:
        publisher = (posting.get("raw") or {}).get("publisher") or {}
        official = registrable_domain(public_url(publisher.get("homepage")) or url)
    company = (employer_name or posting["company"]).strip()
    if not company or not (official or board):
        return (), None
    questions = []
    if need_employer:
        questions.append((f'{company} official company headquarters main office address corporate contact', None))
    if need_remote:
        modes = " or ".join("on-site" if mode == "onsite" else mode for mode in work_arrangements)
        longest_paragraph = max((posting.get("description") or "").splitlines(), key=len, default="")
        description = words(longest_paragraph).split()
        listing = (words(posting["title"]), " ".join(description[:24])) if len(description) >= 20 else None
        query = f'{company} "{posting["title"]}" hiring countries and whether work from {residence_country} is allowed {modes}'.strip()
        questions.append((query, listing))
    sources = {}
    issue = None
    day = int(time()) // 86400
    board_url = board[0]["url"] if board else None
    # The observer handles caching for benchmark arms, including requests with different limits.
    research_query = _research if provider_observer.get() is None else _research.__wrapped__
    for query, listing in questions:
        try:
            found = research_query(query, official, board_url, company, day, listing)
        except exa_client.ExaError as error:
            reason = failure_reason(error)
            event("employer_research_unavailable", level="warn", provider="exa", reason=reason)
            if reason in (EXA_QUOTA_ERROR, LIFETIME_BUDGET_ERROR):
                issue = reason
                break
            issue = "employer_research_unavailable"
            continue
        sources.update((source["url"], source) for source in found)
    return tuple(sources.values())[:8], issue
