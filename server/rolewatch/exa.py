"""Search Exa for published job posting leads."""
from .boards.common import url_parts
from .collector import PUBLIC_JOB_DOMAINS, ats_lead, canonical_ats_url, posting_key
from .exa_client import post
from .web_postings import public_url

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
