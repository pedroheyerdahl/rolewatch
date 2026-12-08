"""iCIMS career portals: paged search listings and JobPosting data on each job page."""
import re
from urllib.parse import urljoin, urlsplit

from .. import source_http
from .career import JobBoardHTML, page_job_postings, schema_posting
from .common import Adapter, TENANT, exact_routes

_DOMAIN = "icims.com"
_HOST = re.compile(rf"(?:{TENANT})\.{re.escape(_DOMAIN)}")
_POSTING = re.compile(r"/jobs/(\d{1,12})(?:/[^/]{1,300})?/job")
# A portal past its last search page lists nothing. This bounds a portal that never stops.
MAX_LISTING_PAGES = 500


def _lead(parts, path):
    if _HOST.fullmatch(parts.hostname) and (match := _POSTING.fullmatch(path)):
        return parts.hostname.split(".")[0], f"https://{parts.hostname}/jobs", match[1]
    return None


def _page(url):
    parser = JobBoardHTML()
    parser.feed(source_http.fetch(url, "text/html").decode("utf-8", errors="replace"))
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
    jobs = page_job_postings(url)
    if jobs is None:
        return None
    if len(jobs) != 1 or not jobs[0].get("title") or not jobs[0].get("description"):
        raise ValueError("Invalid iCIMS posting details")
    job = jobs[0]
    declared = _POSTING.fullmatch(urlsplit(job["url"]).path) if isinstance(job.get("url"), str) else None
    if declared and declared[1] != req:
        raise ValueError("iCIMS posting belongs to another requisition")
    return schema_posting(job, req, f"{source['url']}/{req}/job")


ADAPTER = Adapter(
    (_HOST, re.compile(r"/(jobs)/?"), ""),
    lead=_lead, detail_targets=_targets, fetch_detail=_detail, search_domains=(_DOMAIN,),
)
