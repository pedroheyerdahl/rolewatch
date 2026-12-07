"""Search Exa for published job posting leads."""
from .boards.common import url_parts
from .boards import PUBLIC_JOB_DOMAINS, ats_lead, canonical_ats_url, posting_key
from .exa_client import ContentsError, post
from .boards.common import public_url, registrable_domain

RESULTS_PER_QUERY = 25
CAREER_SUBPAGE_LIMIT = 5


def search(query: str, *, step, open_web=False, limit=None,
           residence=None, site=None, include_job_boards=False) -> list[dict]:
    """Search supported job boards, the open web, or an observed employer host."""
    limit = RESULTS_PER_QUERY if limit is None else limit
    payload = {"query": query, "type": "auto", "numResults": limit,
               "contents": {"highlights": True}}
    domain = None
    if site:
        domain = registrable_domain("https://" + site)
        if not domain:
            return []
        payload["includeDomains"] = [domain, "*." + domain]
        if include_job_boards:
            payload["includeDomains"].extend(PUBLIC_JOB_DOMAINS)
    elif not open_web:
        payload["includeDomains"] = PUBLIC_JOB_DOMAINS
        if residence:
            payload["userLocation"] = residence
    result = post("search", payload, step=step)
    return _posting_leads(result["results"][:limit], open_web=open_web, domain=domain,
                          include_job_boards=include_job_boards)


def career_subpages(url, terms, *, step):
    """Find candidates from a verified careers index. Exact openings are fetched live later."""
    result = post("contents", {
        "urls": [url], "maxAgeHours": 6, "subpages": CAREER_SUBPAGE_LIMIT,
        "subpageTarget": [*(term[:100] for term in terms[:3]), "job openings"], "highlights": True,
    }, ContentsError, step=step)
    pages = (page for row in result["results"] if isinstance(row, dict)
             for page in (row.get("subpages") or []))
    return _posting_leads(pages, domain=registrable_domain(url), include_job_boards=True)


def _posting_leads(results, *, open_web=False, domain=None, include_job_boards=False):
    leads = {}
    for item in results:
        parts = url_parts(item.get("url")) if isinstance(item, dict) else None
        if not parts:
            continue
        lead = ats_lead(item["url"])
        if (domain and parts.hostname != domain and not parts.hostname.endswith("." + domain)
                and not (include_job_boards and lead)):
            continue
        if lead:
            url = canonical_ats_url(parts)
            source, req = lead
            key = posting_key(source["kind"], source["url"], req)
        elif (open_web or domain) and (url := public_url(item["url"])):
            key = url
        else:
            continue
        if key in leads:
            continue
        highlights = item.get("highlights")
        highlights = highlights if isinstance(highlights, list) else ()
        # PostgreSQL text cannot hold the NUL bytes that sometimes appear in Exa results.
        excerpts = (value.replace("\x00", "") for value in highlights if isinstance(value, str))
        excerpt = next((value for value in excerpts if value.strip()), "")
        title = str(item.get("title") or "").replace("\x00", "") or url
        leads[key] = {"url": url, "title": title[:300], "highlight": excerpt[:650]}
    return list(leads.values())
