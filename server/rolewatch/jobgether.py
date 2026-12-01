"""Treat public Jobgether search results as leads for employer verification."""
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from itertools import product, zip_longest
from urllib.parse import urlencode, urlsplit

from . import collector
from .web_postings import public_url

API = "https://jobgether.com/api/v1/jobs"
PAGE_SIZE = 25
MATCHES_PER_SEARCH = 4


def words(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def contains_phrase(text, phrase):
    return f" {words(phrase)} " in f" {words(text)} "


def _search(keyword, location):
    matches = []
    for page in (1, 2):
        params = urlencode({"keyword": keyword, "locations": location, "sort": "relevance",
                            "remoteType": "full-remote", "limit": PAGE_SIZE, "page": page})
        try:
            data = collector._fetch_json(f"{API}?{params}", timeout=10)
            if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
                raise ValueError("Jobgether did not return a job list.")
        except (ValueError, OSError) as error:
            return matches, f"{keyword} / {location}: {error}"
        for row in data["jobs"][:PAGE_SIZE]:
            if not isinstance(row, dict):
                continue
            title, company = row.get("title"), row.get("company")
            if not isinstance(title, str) or not isinstance(company, str):
                continue
            title, company = title.strip(), company.strip()
            url = public_url(row.get("url"))
            if (not url or urlsplit(url).hostname not in {"jobgether.com", "www.jobgether.com"}
                    or not urlsplit(url).path.startswith("/offer/")):
                continue
            if 0 < len(title) <= 250 and 0 < len(company) <= 150 and contains_phrase(title, keyword):
                matches.append({"title": title, "company": company, "url": url})
                if len(matches) == MATCHES_PER_SEARCH:
                    return matches, None
        pagination = data.get("pagination")
        if not isinstance(pagination, dict) or pagination.get("hasMore") is not True:
            break
    return matches, None


def candidates(brief):
    """Search saved title families and interleave their best leads before resolving links."""
    keywords = {}
    for title in brief["titles"]:
        keyword = re.sub(r"^(?:senior|staff|principal|lead|junior|hands-on)\s+", "", title, flags=re.I)
        keyword = {"applied ai engineer": "AI Engineer",
                   "forward deployed ai engineer": "Forward Deployed Engineer"}.get(words(keyword), keyword)
        if words(keyword):
            keywords.setdefault(words(keyword), keyword)
    residence = brief["residence"]
    country = unicodedata.normalize("NFKD", collector._COUNTRIES["names"][residence])
    slug = "-".join(re.findall(r"[a-z0-9]+", country.encode("ascii", "ignore").decode().lower()))
    # Brazil results lean local. South America also surfaces remote-anywhere listings.
    locations = (slug, "south-america") if residence == "BR" else (slug,)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda args: _search(*args), product(keywords.values(), locations)))
    groups = [matches for matches, _ in results]
    offers = {}
    for batch in zip_longest(*groups):
        for offer in batch:
            if offer:
                key = words(offer["company"]), words(offer["title"])
                offers.setdefault(key, offer)
    return list(offers.values()), [error for _, error in results if error]
