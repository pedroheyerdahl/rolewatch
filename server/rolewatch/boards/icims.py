"""iCIMS career portals: paged search listings and JobPosting data on each job page."""
import html
import re
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit

from .. import source_http
from .career import JobBoardHTML, job_postings_from_html, schema_posting
from .common import Adapter, TENANT, exact_routes
from .facts import no_place

_DOMAIN = "icims.com"
_HOST = re.compile(rf"(?:{TENANT})\.{re.escape(_DOMAIN)}")
_POSTING = re.compile(r"/jobs/(?P<req>\d{1,12})(?:/[^/]{1,300})?/job")
# A portal past its last search page lists nothing. This bounds a portal that never stops.
MAX_LISTING_PAGES = 500
# The page header's location field, which a portal fills in where its markup's address is only placeholders.
_HEADER_LOCATIONS = re.compile(r'field-label">\s*Job Locations?\s*</span>\s*<span[^>]*>(?P<places>[^<]{1,500})</span>')


def _page(url):
    parser = JobBoardHTML()
    parser.feed(source_http.fetch_text(url))
    return parser


def _targets(source, exact, *, exact_only):
    targets = set(exact)
    if not exact_only:
        for page in range(MAX_LISTING_PAGES):
            index = f"{source['url']}/search?pr={page}&in_iframe=1"
            listed = dict(exact_routes(source, ADAPTER, [urljoin(index, link) for link in _page(index).links],
                                       strict=False))
            if not listed.keys() - targets:
                break
            targets.update(listed)
        else:
            raise ValueError("iCIMS search did not end")
    return sorted(targets)


def _detail(source, req):
    url = f"{source['url']}/{req}/job?in_iframe=1"
    try:
        page = source_http.fetch_text(url)
    except HTTPError as exc:
        if exc.code in (404, 410):
            exc.close()
            return None
        raise
    jobs = job_postings_from_html(page)
    if len(jobs) != 1 or not jobs[0].get("title") or not jobs[0].get("description"):
        raise ValueError("Invalid iCIMS posting details")
    job = jobs[0]
    declared = _POSTING.fullmatch(urlsplit(job["url"]).path) if isinstance(job.get("url"), str) else None
    if declared and declared["req"] != req:
        raise ValueError("iCIMS posting belongs to another requisition")
    return schema_posting(_with_header_locations(job, page), req, f"{source['url']}/{req}/job")


def _with_header_locations(job, page):
    """The posting with the page header's locations, such as `US` or `US-MA-Needham`, as its addresses when every part
    of its markup's addresses is a placeholder such as `UNAVAILABLE`, as some portals publish."""
    locations = job.get("jobLocation") or []
    addresses = [item.get("address") for item in (locations if isinstance(locations, list) else [locations])
                 if isinstance(item, dict)]
    parts = [value for address in addresses if isinstance(address, dict) for key, value in address.items()
             if not key.startswith("@") and isinstance(value, str) and value.strip()]
    header = _HEADER_LOCATIONS.search(page)
    if not header or any(not no_place(part) for part in parts) or any(isinstance(a, str) for a in addresses):
        return job
    places = [" ".join(html.unescape(place).split()) for place in header["places"].split("|")]
    return {**job, "jobLocation": [{"@type": "Place", "address": place} for place in places if place]}


ADAPTER = Adapter(
    (_HOST, re.compile(r"/(jobs)/?")),
    opening=(_POSTING.pattern, "https://{host}/jobs", None), detail_targets=_targets, fetch_detail=_detail, search_domains=(_DOMAIN,),
)
