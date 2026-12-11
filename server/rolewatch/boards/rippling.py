"""Rippling career-site listings and opening details."""
import re
from urllib.parse import urlencode, urlsplit

from .. import source_http
from .common import SITE_SLUG, Adapter, ListedRow, format_description, match_opening, opening_path, pages, range_pay, url_parts

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_BOARD = re.compile(rf"/platform/api/ats/v1/board/({SITE_SLUG})/jobs/?")
PAGE_SIZE = 100


def _targets(source, exact, *, exact_only):
    """List each opening once with every location the board repeats it under."""
    slug = _BOARD.fullmatch(urlsplit(source["url"]).path)[1]
    listing = f"https://ats.rippling.com/api/v2/board/{slug}/jobs?"
    openings = {}
    for row in pages(lambda offset: source_http.fetch_json(listing + urlencode(
            {"page": offset // PAGE_SIZE, "pageSize": PAGE_SIZE})), "items", "totalItems",
            lambda row: (row.get("id"), str(row.get("locations")))):
        if not isinstance(row.get("id"), str) or not re.fullmatch(_UUID, row["id"]):
            raise ValueError("Invalid Rippling listing row")
        opening = openings.setdefault(row["id"], {"id": row["id"], "locations": []})
        opening["locations"] += [item for item in row.get("locations") or []
                                 if isinstance(item, dict) and item not in opening["locations"]]
    return [ListedRow(req, row) for req, row in openings.items() if not exact_only or req in exact]


def _detail(source, target):
    req, row = target.requisition, target.row
    # The listing just named this opening, so a missing detail is a failed read, not a closure.
    job = source_http.fetch_json(f"{source['url']}/{req}")
    description = job.get("description") if isinstance(job, dict) else None
    parts = url_parts(job.get("url")) if isinstance(job, dict) else None
    lead = match_opening(ADAPTER, parts, opening_path(parts)) if parts else None
    if (not isinstance(description, dict) or job.get("uuid") != req or not job.get("name")
            or not lead or lead[1].casefold() != source["url"].casefold() or lead[2] != req):
        raise ValueError("Invalid Rippling opening details")
    locations = row["locations"]
    workplaces = {item.get("workplaceType") for item in locations}
    employment = job.get("employmentType") if isinstance(job.get("employmentType"), dict) else {}
    return {**job, "id": req, "title": job["name"], "locations": locations,
            "place_labels": [item.get("name") for item in locations] or job.get("workLocations") or [],
            "workplaceType": workplaces.pop() if len(workplaces) == 1 else None,
            "employmentType": employment.get("label"), "first_published": job.get("createdOn")}


def pay_ranges(raw):
    return [item for item in raw.get("payRangeDetails") or [] if isinstance(item, dict)]


def _salary(raw):
    ranges = [(item.get("location"), range_pay(item.get("rangeStart"), item.get("rangeEnd"),
                                                item.get("currency"), item.get("frequency")))
              for item in pay_ranges(raw)]
    ranges = [(place, pay) for place, pay in ranges if pay[0] != "Not disclosed"]
    if not ranges:
        return "Not disclosed", None
    # Ranges for several markets need the assessment model to compare the applicable one.
    text = " | ".join(f"{pay[0]} ({place})" if place else pay[0] for place, pay in ranges)
    return text, ranges[0][1][1] if len(ranges) == 1 else None


ADAPTER = Adapter(
    (("api.rippling.com",), _BOARD),
    opening=(rf"/(?:[a-z]{{2}}-[A-Z]{{2}}/)?(?P<company>{SITE_SLUG})/jobs/(?P<req>{_UUID})",
             "https://api.rippling.com/platform/api/ats/v1/board/{name}/jobs", None),
    public_host=("ats.rippling.com",), detail_targets=_targets, fetch_detail=_detail, salary=_salary,
    description=lambda raw: format_description([("Role", raw["description"].get("role")),
                                                ("Company", raw["description"].get("company"))]),
    search_domains=("ats.rippling.com",),
)
