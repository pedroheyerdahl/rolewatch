"""Pinpoint career-site postings feed."""
import re

from .. import source_http
from .common import Adapter, TENANT, format_description, https_parts, range_pay

_HOST = re.compile(rf"({TENANT})\.pinpointhq\.com")
_OPENING = r"/(?:[a-z]{2}(?:-[A-Za-z]{2})?/)?postings/(?P<req>[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"
_SECTIONS = (("description", None), ("key_responsibilities", "key_responsibilities_header"),
             ("skills_knowledge_expertise", "skills_knowledge_expertise_header"), ("benefits", "benefits_header"))


def _read_board(source):
    payload = source_http.fetch_json(source["url"])
    postings = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(postings, list) or not all(isinstance(row, dict) for row in postings):
        raise ValueError("Invalid Pinpoint postings response")
    board_host = https_parts(source["url"]).hostname
    rows = []
    for row in postings:
        parts = https_parts(row.get("url"))
        match = re.fullmatch(_OPENING, parts.path.rstrip("/"))
        if parts.hostname != board_host or not match or not row.get("title"):
            raise ValueError("Invalid Pinpoint posting")
        # The public link carries the posting UUID. The numeric ID is internal.
        rows.append({**row, "id": match["req"], "workplaceType": row.get("workplace_type"),
                     "employmentType": row.get("employment_type")})
    return rows


def places(raw):
    location = raw.get("location") if isinstance(raw.get("location"), dict) else {}
    return [location.get("name")]


def pay(raw):
    if raw.get("compensation_visible") is not True:
        return None
    return {key: raw[key] for key in ("compensation", "compensation_minimum", "compensation_maximum",
                                      "compensation_currency", "compensation_frequency") if raw.get(key) not in (None, "")}


def _salary(raw):
    terms = pay(raw) or {}
    return range_pay(terms.get("compensation_minimum"), terms.get("compensation_maximum"),
                     terms.get("compensation_currency"), terms.get("compensation_frequency"))


ADAPTER = Adapter(
    (_HOST, re.compile(r"/(postings)\.json"), ""),
    opening=(_OPENING, "https://{host}/postings.json", None),
    read_board=_read_board, places=places, salary=_salary,
    description=lambda raw: format_description([((raw.get(header) or "Details") if header else "Role", raw.get(field))
                                                for field, header in _SECTIONS]),
    search_domains=("pinpointhq.com",),
)
