"""Breezy listings and public opening pages."""
import re

from .. import source_http
from .common import Adapter, TENANT, VisibleText, plain

_BREEZY_DOMAIN = "breezy.hr"
_BREEZY_HOST = re.compile(rf"({TENANT})\.{re.escape(_BREEZY_DOMAIN)}")
_BREEZY_POSTING = r"/p/(?P<req>[0-9a-f]{14})(?:-[A-Za-z0-9-]+)?"


def _breezy_targets(source, exact, *, exact_only):
    rows = source_http.fetch_json(source["url"])
    if not isinstance(rows, list) or not all(isinstance(row, dict) and row.get("id") for row in rows):
        raise ValueError("Invalid Breezy board response")
    return [row for row in rows if not exact_only or row["id"] in exact]


def _breezy_screening(raw, screening):
    locations = raw.get("locations") or [raw.get("location")]
    details = [plain(location.get("remote_details")) for location in locations if isinstance(location, dict)]
    return list(dict.fromkeys([*screening, *filter(None, details)]))


def _breezy_salary(raw):
    text = plain(raw["salary"]) if isinstance(raw.get("salary"), str) else ""
    return text or "Not disclosed", None


class _BreezyDescription(VisibleText):
    def __init__(self):
        super().__init__()
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "div" and (self.depth or "description" in (dict(attrs).get("class") or "").split()):
            self.depth += 1
        if self.depth:
            super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if self.depth:
            super().handle_endtag(tag)
            if tag == "div":
                self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            super().handle_data(data)


def _breezy_detail(source, row):
    slug = row.get("friendly_id")
    match = re.fullmatch(_BREEZY_POSTING, f"/p/{slug}")
    if not match or match["req"] != row.get("id") or not row.get("name"):
        raise ValueError("Invalid Breezy listing identity")
    url = source["url"][:-len("/json")] + match[0]
    parser = _BreezyDescription()
    parser.feed(source_http.fetch(url, "text/html").decode("utf-8", errors="replace"))
    parser.close()
    description = plain("".join(parser.parts))
    if not description:
        raise ValueError("Breezy opening lacks a published description")
    locations = [loc for loc in (row.get("locations") or [row.get("location")]) if isinstance(loc, dict)]
    places = [plain(loc.get("name") or (loc.get("country") or {}).get("name")) for loc in locations]
    remote = [place for place, loc in zip(places, locations) if loc.get("is_remote") is True]
    workplace = "Remote" if remote else ("OnSite" if locations and all(loc.get("is_remote") is False for loc in locations) else None)
    return {**row, "title": row["name"], "url": url, "description": description,
            "place_labels": places, "screening_locations": remote or places,
            "workplaceType": workplace, "first_published": row.get("published_date")}


ADAPTER = Adapter(
    (_BREEZY_HOST, re.compile(r"/(json)/?"), ""),
    opening=(_BREEZY_POSTING, "https://{host}/json", None),
    detail_targets=_breezy_targets, target_requisition=lambda _source, row: row["id"], fetch_detail=_breezy_detail, salary=_breezy_salary, screening=_breezy_screening,
    search_domains=(_BREEZY_DOMAIN,),
)
