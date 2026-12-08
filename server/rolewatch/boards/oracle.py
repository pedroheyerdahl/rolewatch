"""Oracle Recruiting Cloud career sites, read through the API their public candidate pages use."""
import re
from urllib.parse import urlsplit

from .. import source_http
from .common import Adapter, TENANT, format_description

_DOMAIN = "oraclecloud.com"
_HOST = re.compile(rf"(?:{TENANT})\.fa(?:\.[a-z0-9-]{{1,30}})?\.{re.escape(_DOMAIN)}")
_SITE = r"CX_[A-Za-z0-9_]{1,40}"
_POSTING = re.compile(rf"/hcmUI/CandidateExperience/[a-z]{{2}}(?:-[A-Za-z]{{2}})?/sites/({_SITE})/job/(\d{{1,20}})")
LISTING_PAGE_SIZE = 200


def _site(source):
    parts = urlsplit(source["url"])
    return parts.hostname, parts.path.rsplit("/", 1)[-1]


def _api(host, resource):
    return f"https://{host}/hcmRestApi/resources/latest/{resource}"


def _lead(parts, path):
    if _HOST.fullmatch(parts.hostname) and (match := _POSTING.fullmatch(path)):
        site, req = match.groups()
        return parts.hostname.split(".")[0], f"https://{parts.hostname}/hcmUI/CandidateExperience/en/sites/{site}", req
    return None


def _items(payload):
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError("Invalid Oracle Recruiting response")
    return items


def _listing_page(source, offset):
    host, site = _site(source)
    items = _items(source_http.fetch_json(_api(host, (
        "recruitingCEJobRequisitions?onlyData=true&expand=requisitionList"
        f"&finder=findReqs;siteNumber={site},limit={LISTING_PAGE_SIZE},offset={offset},sortBy=POSTING_DATES_DESC"))))
    if len(items) != 1:
        raise ValueError("Invalid Oracle Recruiting listing")
    return items[0]


def _targets(source, exact, *, exact_only):
    targets = set(exact)
    offset, seen = 0, set()
    while not exact_only:
        rows = _listing_page(source, offset).get("requisitionList")
        if not isinstance(rows, list) or not all(isinstance(row, dict) and isinstance(row.get("Id"), str)
                                                 for row in rows):
            raise ValueError("Invalid Oracle Recruiting listing")
        ids = {row["Id"] for row in rows}
        if ids and ids <= seen:
            raise ValueError("Oracle Recruiting repeated a listing page")
        seen |= ids
        # Sites also list deleted requisitions, as <id>_<id>_ORA_DELETED.
        targets.update(req for req in ids if req.isdecimal())
        # TotalJobsCount can count one more requisition than the pages hold, so a short page ends the listing.
        if len(rows) < LISTING_PAGE_SIZE:
            break
        offset += len(rows)
    return sorted(targets)


def _detail(source, req):
    host, site = _site(source)
    items = _items(source_http.fetch_json(_api(
        host, f'recruitingCEJobRequisitionDetails?expand=all&onlyData=true&finder=ById;Id="{req}",siteNumber={site}')))
    if not items:
        return None  # The site no longer posts this requisition.
    job = items[0]
    if str(job.get("Id")) != req or not job.get("Title") or not job.get("ExternalDescriptionStr"):
        raise ValueError("Oracle posting lacks an ID, title or description")
    secondary = [item for item in job.get("secondaryLocations") or [] if isinstance(item, dict)]
    places = [job.get("PrimaryLocation"), *(item.get("Name") for item in secondary)]
    url = f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{req}"
    return {"requisition": job, "id": req, "title": job["Title"], "url": url,
            "description": format_description([
                ("Role", job["ExternalDescriptionStr"]),
                ("Responsibilities", job.get("ExternalResponsibilitiesStr")),
                ("Qualifications", job.get("ExternalQualificationsStr")),
                ("About the employer", job.get("CorporateDescriptionStr")),
            ]),
            "place_labels": [place for place in places if isinstance(place, str) and place],
            "workplaceType": job.get("WorkplaceType"),
            "first_published": job.get("ExternalPostedStartDate"), "timeType": job.get("JobSchedule")}


ADAPTER = Adapter(
    (_HOST, re.compile(rf"/hcmUI/CandidateExperience/en/sites/({_SITE})"), ""),
    lead=_lead, detail_targets=_targets, fetch_detail=_detail, search_domains=(_DOMAIN,),
)
