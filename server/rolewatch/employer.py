"""Find public evidence tied to the same employer as the job posting."""
import re
from functools import lru_cache
from time import time
from urllib.parse import urlsplit

from .telemetry import EXA_QUOTA_ERROR, LIFETIME_BUDGET_ERROR, event, failure_reason
from . import exa_client
from .boards import ats_lead
from .boards.common import public_url, registrable_domain
from .countries import country_code
from .paid_usage import provider_observer
from .web_postings import employer_brand


RESEARCH_RESULT_LIMIT = 8
RESEARCH_TEXT_CHARS = 4500
WELLFOUND_REMOTE_MARKET = re.compile(
    r"^[ \t#*]*Hires remotely in[ \t*]*\r?\n(?:[ \t]*\r?\n)*([^\r\n]+)"
    r"(?=\r?\n(?:[ \t]*\r?\n)*[ \t#*]*(?:Visa Sponsorship|Relocation|About the job)\b)",
    re.M | re.I,
)


def words(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def public_links(text):
    return (url for link in re.findall(r'https://[^\s()<>"\]]+', text)
            if (url := public_url(link.rstrip(".,;"))))


def wellfound_applicant_location(url, page, brand, listing):
    if not listing or registrable_domain(url) != "wellfound.com" or not urlsplit(url).path.startswith("/jobs/"):
        return None
    title, excerpt, native_url, markets = listing
    text = page["text"][:RESEARCH_TEXT_CHARS]
    page_title = words(str(page.get("title") or ""))
    if not (page_title == title or page_title.startswith(f"{title} at ")) or excerpt not in words(text):
        return None
    market = WELLFOUND_REMOTE_MARKET.search(text)
    if not market:
        return None
    label = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", market[1]).strip(" *#")
    country = country_code(label)
    if not country:
        return None
    links = list(public_links(text))
    native_job = ats_lead(native_url)
    exact_link = native_job and any(ats_lead(link) == native_job for link in links)
    matches_market = markets == (country,) and any(
        (domain := registrable_domain(link)) and domain.partition(".")[0].replace("-", "") == brand for link in links
    )
    if exact_link or matches_market:
        return {"source": "Hires remotely in", "value": {"country": country, "label": market[0].strip()}}
    return None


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
            len(site_brand) >= 4 and site_brand in brand
            and any(lead[0]["url"] == board_url for link in public_links(text) if (lead := ats_lead(link))))
        applicant_location = wellfound_applicant_location(url, page, brand, listing)
        if site == official_domain or (not official_domain and board_url and same_brand) or applicant_location:
            highlights = page.get("highlights")
            excerpts = [item for item in highlights if isinstance(item, str)][:3] if isinstance(highlights, list) else []
            source = {"url": url, "text": "\n\n".join(excerpts)[:3000] + "\n\n" + text[:RESEARCH_TEXT_CHARS]}
            if applicant_location:
                source["source_facts"] = {"applicant_locations": [applicant_location]}
            sources.append(source)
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
        facts = posting.get("source_facts") or {}
        places = facts.get("applicant_locations") or facts.get("worksites") or ()
        markets = tuple(sorted({code for row in places if isinstance(value := row["value"], dict)
                                and (code := country_code(value.get("country")))}))
        listing = (words(posting["title"]), " ".join(description[:24]), url, markets) if len(description) >= 20 else None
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
