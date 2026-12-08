"""BambooHR career-site listings and opening details."""
import re
from urllib.parse import urlsplit

from .. import source_http
from .common import Adapter, TENANT, plain

_HOST = re.compile(rf"({TENANT})\.bamboohr\.com")
WORKPLACES = {"0": "OnSite", "1": "Remote", "2": "Hybrid"}


def _targets(source, exact, *, exact_only):
    payload = source_http.fetch_json(source["url"])
    rows = payload.get("result") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) and str(row.get("id", "")).isdecimal() for row in rows):
        raise ValueError("Invalid BambooHR listing response")
    return [row for row in rows if not exact_only or str(row["id"]) in exact]


def location(raw):
    """Prefer the structured ATS address and fall back to the legacy city and state."""
    ats = raw.get("atsLocation") if isinstance(raw.get("atsLocation"), dict) else {}
    legacy = raw.get("location") if isinstance(raw.get("location"), dict) else {}
    source = ats if any(ats.get(key) for key in ("city", "state", "province", "country")) else legacy
    path = "atsLocation" if source is ats else "location"
    return path, source.get("city"), source.get("state") or source.get("province"), source.get("country") or source.get("addressCountry")


def _detail(source, row):
    req = str(row["id"])
    host = urlsplit(source["url"]).hostname
    # The listing just named this opening, so a missing detail is a failed read. Only a reported status closes it.
    payload = source_http.fetch_json(f"https://{host}/careers/{req}/detail")
    result = payload.get("result") if isinstance(payload, dict) else None
    job = result.get("jobOpening") if isinstance(result, dict) else None
    if (not isinstance(job, dict) or not str(job.get("jobOpeningStatus") or "").strip()
            or job.get("jobOpeningShareUrl") not in (None, f"https://{host}/careers/{req}")):
        raise ValueError("Invalid BambooHR opening response")
    if job.get("jobOpeningStatus") != "Open":
        return None
    if not job.get("jobOpeningName") or not plain(job.get("description")):
        raise ValueError("Invalid BambooHR opening details")
    raw = {**row, **job, "id": req}
    _, city, region, country = location(raw)
    return {**raw, "title": job["jobOpeningName"], "url": f"https://{host}/careers/{req}",
            "place_labels": [", ".join(filter(None, (city, region, country)))],
            "workplaceType": "Remote" if job.get("isRemote") is True else WORKPLACES.get(str(job.get("locationType"))),
            "employmentType": job.get("employmentStatusLabel"), "first_published": job.get("datePosted")}


def _salary(raw):
    text = plain(raw.get("compensation")) if isinstance(raw.get("compensation"), str) else ""
    return text or "Not disclosed", None


ADAPTER = Adapter(
    (_HOST, re.compile(r"/careers/(list)/?"), ""),
    opening=(r"/careers/(?P<req>\d+)(?:/detail)?", "https://{host}/careers/list", None),
    detail_targets=_targets, fetch_detail=_detail, salary=_salary,
    search_domains=("bamboohr.com",),
)
