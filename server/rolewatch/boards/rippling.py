"""Rippling career-site listings and opening details."""
import re

from .. import source_http
from .common import SITE_SLUG, Adapter, format_description, match_opening, opening_path, url_parts

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_BOARD = re.compile(rf"/platform/api/ats/v1/board/({SITE_SLUG})/jobs/?")


def _targets(source, exact, *, exact_only):
    """List each opening once: the board repeats an opening for every location, and its detail lists them all."""
    rows = source_http.fetch_json(source["url"])
    if not isinstance(rows, list) or not all(
            isinstance(row, dict) and isinstance(row.get("uuid"), str) and re.fullmatch(_UUID, row["uuid"]) for row in rows):
        raise ValueError("Invalid Rippling listing")
    return [req for req in dict.fromkeys(row["uuid"] for row in rows) if not exact_only or req in exact]


def _detail(source, req):
    # The listing just named this opening, so a missing detail is a failed read, not a closure.
    job = source_http.fetch_json(f"{source['url']}/{req}")
    description = job.get("description") if isinstance(job, dict) else None
    parts = url_parts(job.get("url")) if isinstance(job, dict) else None
    lead = match_opening(ADAPTER, parts, opening_path(parts)) if parts else None
    if (not isinstance(description, dict) or job.get("uuid") != req or not job.get("name")
            or not lead or lead[1].casefold() != source["url"].casefold() or lead[2] != req):
        raise ValueError("Invalid Rippling opening details")
    employment = job.get("employmentType") if isinstance(job.get("employmentType"), dict) else {}
    return {**job, "id": req, "title": job["name"], "place_labels": job.get("workLocations") or [],
            "employmentType": employment.get("label"), "first_published": job.get("createdOn")}


ADAPTER = Adapter(
    (("api.rippling.com",), _BOARD),
    opening=(rf"/(?:[a-z]{{2}}-[A-Z]{{2}}/)?(?P<company>{SITE_SLUG})/jobs/(?P<req>{_UUID})",
             "https://api.rippling.com/platform/api/ats/v1/board/{name}/jobs", None),
    public_host=("ats.rippling.com",), detail_targets=_targets, fetch_detail=_detail,
    description=lambda raw: format_description([("Role", raw["description"].get("role")),
                                                ("Company", raw["description"].get("company"))]),
    search_domains=("ats.rippling.com",),
)
