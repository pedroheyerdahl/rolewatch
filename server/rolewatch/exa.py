"""Search Exa for published job posting leads and company references."""
import re
from urllib.parse import unquote, urlsplit

from .boards.common import url_parts
from .collector import PUBLIC_JOB_DOMAINS, ats_lead, canonical_ats_url, posting_key
from .exa_client import post
from .web_postings import employer_brand, public_url, registrable_domain

RESULTS_PER_QUERY = 25


def search(query: str, *, open_web=False, limit=RESULTS_PER_QUERY,
           residence=None, site=None) -> list[dict]:
    """Search supported job boards, the open web, or an observed employer host."""
    payload = {"query": query, "type": "auto", "numResults": limit,
               "contents": {"highlights": True}}
    if site:
        payload["includeDomains"] = [site]
    elif not open_web:
        payload["includeDomains"] = PUBLIC_JOB_DOMAINS
        if residence:
            payload["userLocation"] = residence
    result = post("search", payload)
    leads = {}
    for item in result["results"][:payload["numResults"]]:
        parts = url_parts(item.get("url")) if isinstance(item, dict) else None
        if not parts or (site and parts.hostname.removeprefix("www.") != site):
            continue
        lead = ats_lead(item["url"])
        if lead:
            url = canonical_ats_url(parts)
            source, req = lead
            key = posting_key(source["kind"], source["url"], req)
        elif (open_web or site) and (url := public_url(item["url"])):
            key = url
        else:
            continue
        if key in leads:
            continue
        highlights = item.get("highlights")
        excerpt = next((value for value in highlights if isinstance(value, str) and value.strip()), "") if isinstance(highlights, list) else ""
        leads[key] = {"url": url, "title": str(item.get("title") or url)[:300], "highlight": excerpt[:650]}
    return list(leads.values())


def publisher_sources(company):
    """Find websites explicitly listed by independent company profiles."""
    result = post("search", {
        "query": f'"{company}" official company website', "type": "auto", "numResults": 4,
        "includeDomains": ["en.wikipedia.org", "sacra.com"], "contents": {"text": {"maxCharacters": 6000}},
    })
    sources = {}
    brand = employer_brand(company)
    for article in result["results"][:4]:
        if not isinstance(article, dict) or not (source := public_url(article.get("url"))):
            continue
        parts = urlsplit(source)
        title = str(article.get("title") or "")
        text = article.get("text")
        if parts.query or not isinstance(text, str):
            continue
        if parts.hostname == "en.wikipedia.org" and parts.path.startswith("/wiki/") and ":" not in unquote(parts.path):
            title = title.partition(" (")[0]
            field = re.search(r"^\|[ \t]*Website[ \t]*\|[ \t]*(\S+)[ \t]*\|[ \t]*$", text, re.M)
        elif parts.hostname == "sacra.com" and re.fullmatch(r"/c/[^/]+/(?:reports/|filings/)?", parts.path):
            title = (title.removesuffix(" | Sacra").removesuffix(" revenue, valuation & funding")
                     .removesuffix(" Reports").removesuffix(" Filings"))
            field = re.search(r"^[ \t]*Website[ \t]*\n\s*(\S+)[ \t]*$", text, re.M)
        else:
            continue
        if field and employer_brand(title) == brand:
            address = field[1].removeprefix("https://").removeprefix("http://")
            domain = registrable_domain(public_url("https://" + address))
            if domain and domain != registrable_domain(source):
                sources.setdefault(domain, source)
    return sources
