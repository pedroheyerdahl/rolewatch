"""Treat public Jobgether search results as leads for employer verification."""
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from itertools import product, zip_longest
from urllib.parse import urlencode, urlsplit

from . import exa, source_http
from .boards.common import plain
from .collector import ats_lead
from .countries import COUNTRIES
from .telemetry import failure_reason, source_failure_category
from .web_postings import employer_brand

API = "https://jobgether.com/api/v1/jobs"
PAGE_SIZE = 25
MATCHES_PER_SEARCH = 4
MAX_OFFERS = 32


def words(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def _search(keyword, location):
    matches = []
    for page in (1, 2):
        params = urlencode({"keyword": keyword, "locations": location, "sort": "relevance",
                            "remoteType": "full-remote", "limit": PAGE_SIZE, "page": page})
        try:
            data = source_http.fetch_json(f"{API}?{params}", timeout=10)
            if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
                raise ValueError("Jobgether did not return a job list.")
        except (ValueError, OSError) as error:
            return matches, {"error": f"{keyword} / {location}: {error}",
                             "category": source_failure_category(failure_reason(error))}
        for row in data["jobs"][:PAGE_SIZE]:
            if not isinstance(row, dict):
                continue
            title, company = row.get("title"), row.get("company")
            if not isinstance(title, str) or not isinstance(company, str):
                continue
            title, company = title.strip(), company.strip()
            if 0 < len(title) <= 250 and 0 < len(company) <= 150 and employer_brand(company):
                description = row.get("description")
                excerpt = plain(description[:1800])[:450] if isinstance(description, str) else ""
                matches.append({"title": title, "company": company, "excerpt": excerpt})
                if len(matches) == MATCHES_PER_SEARCH:
                    return matches, None
        pagination = data.get("pagination")
        if not isinstance(pagination, dict) or pagination.get("hasMore") is not True:
            break
    return matches, None


def candidates(brief):
    """Search saved title families and interleave their best leads before resolving links."""
    keywords = {words(title): title for title in brief["titles"] if words(title)}
    residence = brief["residence"]
    country = unicodedata.normalize("NFKD", COUNTRIES["names"][residence])
    slug = "-".join(re.findall(r"[a-z0-9]+", country.encode("ascii", "ignore").decode().lower()))
    # Brazil results lean local. South America also surfaces remote-anywhere listings.
    locations = (slug, "south-america") if residence == "BR" else (slug,)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda args: _search(*args), product(keywords.values(), locations)))
    groups = [matches for matches, _ in results]
    offers = {}
    for batch in zip_longest(*groups):
        for offer in filter(None, batch):
            key = employer_brand(offer["company"]), words(offer["title"])
            offers.setdefault(key, offer)
    return list(offers.values())[:MAX_OFFERS], [error for _, error in results if error]


def employer_leads(offer):
    """Search for employer pages and leave title and employer matching to the agent."""
    title, company = offer["title"], offer["company"]
    hits = exa.search(f"{title} at {company} exact employer job posting", open_web=True, limit=6)
    leads = []
    for hit in hits:
        host = urlsplit(hit["url"]).hostname or ""
        native = ats_lead(hit["url"])
        if host == "jobgether.com" or host.endswith(".jobgether.com") or (
                native and employer_brand(native[0]["name"]) == "jobgether"):
            continue
        highlight = f'Jobgether lead: {title} at {company}. Search excerpt: {hit.get("highlight", "")}'
        leads.append({**hit, "highlight": highlight[:650], "needs_offer_match": True})
    return leads
