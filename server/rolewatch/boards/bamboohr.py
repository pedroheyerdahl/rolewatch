"""BambooHR career-site listings and opening details."""
import re
from urllib.parse import urlsplit

from .. import source_http
from .common import Adapter, ListedRow, TENANT, plain
from .facts import BAMBOOHR_WORKPLACES, bamboohr_location

_HOST = re.compile(rf"({TENANT})\.bamboohr\.com")


def _targets(source, exact, *, exact_only):
    payload = source_http.fetch_json(source["url"])
    rows = payload.get("result") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) and str(row.get("id", "")).isdecimal() for row in rows):
        raise ValueError("Invalid BambooHR listing response")
    return [ListedRow(str(row["id"]), row) for row in rows if not exact_only or str(row["id"]) in exact]


def _is_link(url, host, req):
    parts = urlsplit(url)
    return (parts.scheme, parts.hostname, parts.path) == ("https", host, f"/careers/{req}")


def _detail(source, target):
    req, row = target.requisition, target.row
    host = urlsplit(source["url"]).hostname
    # The listing just named this opening, so a missing detail is a failed read. Only a reported status closes it.
    payload = source_http.fetch_json(f"https://{host}/careers/{req}/detail")
    result = payload.get("result") if isinstance(payload, dict) else None
    job = result.get("jobOpening") if isinstance(result, dict) else None
    share = job.get("jobOpeningShareUrl") if isinstance(job, dict) else None
    # The share link spells the tenant in its display case (https://AcmeCo.bamboohr.com/...); hosts ignore case.
    if (not isinstance(job, dict) or not str(job.get("jobOpeningStatus") or "").strip()
            or share is not None and not (isinstance(share, str) and _is_link(share, host, req))):
        raise ValueError("Invalid BambooHR opening response")
    if job.get("jobOpeningStatus") != "Open":
        return None
    if not job.get("jobOpeningName") or not plain(job.get("description")):
        raise ValueError("Invalid BambooHR opening details")
    raw = {**row, **job, "id": req}
    _, city, region, country = bamboohr_location(raw)
    return {**raw, "title": job["jobOpeningName"], "url": f"https://{host}/careers/{req}",
            "place_labels": [", ".join(filter(None, (city, region, country)))],
            "workplaceType": "Remote" if job.get("isRemote") is True else BAMBOOHR_WORKPLACES.get(str(job.get("locationType"))),
            "employmentType": job.get("employmentStatusLabel"), "first_published": job.get("datePosted")}


def _salary(raw):
    text = plain(raw.get("compensation")) if isinstance(raw.get("compensation"), str) else ""
    return text or "Not disclosed", None


ADAPTER = Adapter(
    (_HOST, re.compile(r"/careers/(list)/?")),
    opening=(r"/careers/(?P<req>\d+)(?:/detail)?", "https://{host}/careers/list", None),
    detail_targets=_targets, fetch_detail=_detail, salary=_salary,
    search_domains=("bamboohr.com",),
)
