"""SmartRecruiters listings and opening details."""
import re
from urllib.error import HTTPError
from urllib.parse import urlencode

from .. import source_http
from .common import Adapter, SITE_SLUG, pages


def _smart_targets(source, exact, *, exact_only):
    targets = set(exact)
    if not exact_only:
        board = source["url"]
        for row in pages(lambda offset: source_http.fetch_json(board + "?" + urlencode(
            {"offset": offset, "limit": 100})), "content", "totalFound", lambda row: row["id"]):
            targets.add(str(row["id"]))
    return sorted(targets)


def _smart_detail(source, req):
    if not re.fullmatch(r"\d+", req):
        raise ValueError("Invalid SmartRecruiters posting ID")
    try:
        data = source_http.fetch_json(source["url"] + "/" + req)
    except HTTPError as exc:
        if exc.code in (404, 410):
            return None
        raise
    if not isinstance(data, dict):
        raise ValueError("Invalid SmartRecruiters posting response")
    if data.get("active") is False:
        return None
    sections = (data.get("jobAd") or {}).get("sections") or {}
    description = "\n\n".join(f"<h3>{item.get('title') or ''}</h3>{item['text']}"
                              for item in sections.values() if isinstance(item, dict) and item.get("text"))
    if str(data.get("id")) != req or not data.get("postingUrl") or not data.get("name") or not description:
        raise ValueError("Invalid SmartRecruiters posting details")
    loc = data.get("location") or {}
    label = loc.get("fullLocation") or ", ".join(str(loc[k]) for k in ("city", "region", "country") if loc.get(k))
    workplace = "Hybrid" if loc.get("hybrid") is True else ("Remote" if loc.get("remote") is True else
                 "OnSite" if loc.get("remote") is False else None)
    return {**data, "title": data["name"], "url": data["postingUrl"], "description": description,
            "place_labels": [label], "workplaceType": workplace, "first_published": data.get("releasedDate")}


_JOB_HOSTS = ("jobs.smartrecruiters.com",)


ADAPTER = Adapter(
    (("api.smartrecruiters.com",), re.compile(rf"/v1/companies/({SITE_SLUG})/postings/?")), case_insensitive=True,
    opening=(rf"/(?P<company>{SITE_SLUG})/(?P<req>\d+)(?:-[^/]+)?",
             "https://api.smartrecruiters.com/v1/companies/{name}/postings", None),
    public_host=_JOB_HOSTS, search_domains=_JOB_HOSTS, detail_targets=_smart_targets, fetch_detail=_smart_detail,
)
