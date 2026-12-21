"""Supported job boards and posting identity. `facts.py` reads each board's fields as posting facts."""
import re
from urllib.parse import unquote, urlsplit, urlunsplit

from .. import source_http
from . import (bamboohr, breezy, career, codelitt, feeds, forem, icims, jobtech, jsonld, oracle, personio, pinpoint,
               recruitee, rippling, smartrecruiters, successfactors, taleo, workday)
from .common import (SITE_SLUG, employment_terms, https_parts,
                     match_opening, matches_host, opening_path, plain, url_parts)
from .facts import MAPPINGS, _project, board_facts, fields

ADAPTERS = {
    **feeds.ADAPTERS,
    "workday": workday.ADAPTER,
    "breezy": breezy.ADAPTER,
    "codelitt": codelitt.ADAPTER,
    "smartrecruiters": smartrecruiters.ADAPTER,
    **career.ADAPTERS,
    "recruitee": recruitee.ADAPTER,
    "personio": personio.ADAPTER,
    "pinpoint": pinpoint.ADAPTER,
    "bamboohr": bamboohr.ADAPTER,
    "rippling": rippling.ADAPTER,
    "icims": icims.ADAPTER,
    "oracle": oracle.ADAPTER,
    "taleo": taleo.ADAPTER,
    "successfactors": successfactors.ADAPTER,
    "jobtech": jobtech.ADAPTER,
    "forem": forem.ADAPTER,
    "jsonld": jsonld.ADAPTER,
}
# Public employment-service feeds by kind: the endpoint the index registers and the service that publishes it.
FEEDS = {kind: adapter.feed for kind, adapter in ADAPTERS.items() if adapter.feed}
# Kinds only the index registers: a feed carries many employers' openings, and a JobPosting site is any host, found
# from a validated sitemap. No workspace watches one.
UNWATCHABLE_KINDS = frozenset({*FEEDS, "jsonld"})
# A feed ad that names no employer is saved under this name, never under the feed's publisher.
UNDISCLOSED_EMPLOYER = "Not disclosed"
# Large employers' career sites throttle shared cloud egress, so their reads go through the egress proxy.
ENTERPRISE_KINDS = frozenset(kind for kind, adapter in ADAPTERS.items()
                             if any(map(source_http.proxied, adapter.search_domains)))
DETAIL_BOARDS = frozenset(kind for kind, adapter in ADAPTERS.items() if adapter.fetch_detail)
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,99}$")
_JOBGETHER_REPOST_BOARDS = frozenset(
    endpoint.format("jobgether") for kind, endpoint, _ in feeds.PUBLIC_FEEDS.values() if kind == "lever"
)


# Payload fields read after a posting is stored, beside its mapping's: employer names, publish dates, Greenhouse pay
# and its revision, locations and employment terms (boards.posting_location, boards.posting_employment), and the
# department and team that repost review compares. tests/unit/test_board_facts.py records every reader's lookups.
STORED_FIELDS = fields("id company company_name publisher pay_input_ranges updated_at publishedAt first_published "
                       "place_labels screening_locations workplaceType telecommuting employmentType timeType "
                       "typeOfEmployment department team categories")


def _union(left, right):
    if left is None or right is None:
        return None
    return {key: _union(left[key], right[key]) if key in left and key in right else left.get(key, right.get(key))
            for key in left.keys() | right.keys()}


def stored_shape(kind):
    """The fields of a board payload the index stores: what its mapping and later readers use, and the fields its
    adapter's own readers add (Adapter.stored_fields). The rest repeats the description or goes unread. A field a
    mapping starts reading reaches a stored posting when its board is read again."""
    adapter = ADAPTERS.get(kind)
    return _union(_union(MAPPINGS.get(kind, MAPPINGS["web"])[1], STORED_FIELDS), adapter and adapter.stored_fields or {})


def stored_inputs(kind, raw):
    return _project(raw, stored_shape(kind))


def is_jobgether_repost_board(board_url):
    return board_url.casefold() in _JOBGETHER_REPOST_BOARDS


def validate_source(kind: str, url: str) -> str:
    """Validate and canonicalize an exact supported public ATS board endpoint."""
    if kind not in ADAPTERS:
        raise ValueError("Unsupported public ATS endpoint")
    parts = https_parts(url)
    hostname = career.teamtailor_board_host(parts.hostname) if kind == "teamtailor" else parts.hostname
    adapter = ADAPTERS[kind]
    slug = _route_slug(kind, parts)
    host = matches_host(adapter.route[0], hostname)
    if (not host or parts.fragment
            or (kind == "workday" and host.group(1) != slug)
            or not _SLUG.fullmatch(slug) or slug in (".", "..") or "  " in slug):
        raise ValueError("Unsupported public ATS endpoint")
    # Query parameters are not part of board identity and can carry provider options.
    return urlunsplit(("https", hostname, parts.path.rstrip("/"), parts.query if adapter.query_route else "", ""))


def board_identity(kind: str, url: str) -> str:
    """What makes two validated board URLs one board: the URL, in lower case where the provider ignores case."""
    adapter = ADAPTERS.get(kind)
    return url.lower() if adapter and adapter.case_insensitive else url


# The providers board_identity lower-cases, for SQL that compares board URLs the same way.
CASE_INSENSITIVE_KINDS = sorted(kind for kind, adapter in ADAPTERS.items() if adapter.case_insensitive)


def board_name(kind: str, board_url: str, link: str | None = None) -> str:
    """The employer name a validated board's URL carries: the account in its host or path, or the one employer a
    single-company site serves. A job link on the board names its employer the way the board's adapter does. It labels
    the board until its postings name their employer."""
    if link and (lead := ats_lead(link)) and lead[0]["url"] == board_url:
        return lead[0]["name"]
    adapter, parts = ADAPTERS[kind], https_parts(board_url)
    if employer := career.SITE_EMPLOYERS.get(parts.hostname) or (adapter.opening and adapter.opening[2]):
        return employer
    if isinstance(adapter.route[0], re.Pattern) and not adapter.query_route:
        return parts.hostname.split(".")[0]
    return _route_slug(kind, parts)


def _route_slug(kind, parts):
    adapter = ADAPTERS[kind]
    match = adapter.route[1].fullmatch(adapter.route_target(parts))
    return unquote(match.group(1)) if match else ""


def posting_key(kind: str, board_url: str, requisition: str) -> str:
    return ADAPTERS[kind].posting_key(kind, board_url, requisition)


def ats_identity_key(key: str) -> str:
    """Convert a native posting key to its persisted opening alias."""
    return "ats:" + key.casefold()


def ats_lead(url: str):
    """Derive a board and exact requisition from a supported public job URL."""
    parts = url_parts(url)
    if not parts:
        return None
    if embed := feeds.greenhouse_embed_url(parts):
        parts = urlsplit(embed)
    path = opening_path(parts)
    if lead := feeds.turing_lead(parts, path):
        return lead
    for kind, adapter in ADAPTERS.items():
        if lead := match_opening(adapter, parts, path):
            name, endpoint, requisition = lead
            try:
                return {"kind": kind, "name": name, "url": validate_source(kind, endpoint)}, requisition
            except ValueError:
                return None
    return None


def url_identity_key(url: str):
    """The opening alias a supported job URL names: its board's posting key, with the requisition as the URL writes
    it, or None."""
    if not (lead := ats_lead(url)):
        return None
    board, requisition = lead
    adapter = ADAPTERS[board["kind"]]
    if adapter.url_requisition and (parts := url_parts(url)):
        requisition = adapter.url_requisition(parts, opening_path(parts)) or requisition
    return ats_identity_key(posting_key(board["kind"], board["url"], requisition))


def watchable_board(url: str) -> tuple[str, str]:
    """Resolve a supported careers page, job link, or board endpoint to its public feed."""
    if lead := ats_lead(url):
        kind, board_url = lead[0]["kind"], lead[0]["url"]
    else:
        kind, board_url = _board_index(url)
    if is_jobgether_repost_board(board_url):
        raise ValueError("Use the original employer's job board for postings found on Jobgether.")
    return kind, board_url


def _board_index(url):
    parts = url_parts(url)
    if parts:
        path = parts.path.rstrip("/")
        if parts.hostname in feeds.PUBLIC_FEEDS and re.fullmatch(r"/[^/]+", path):
            kind, endpoint, _ = feeds.PUBLIC_FEEDS[parts.hostname]
            return kind, validate_source(kind, endpoint.format(path[1:]))
        if parts.hostname == "jobs.smartrecruiters.com" and re.fullmatch(rf"/{SITE_SLUG}", path):
            return "smartrecruiters", validate_source(
                "smartrecruiters", smartrecruiters.ADAPTER.opening[1].format(name=path[1:]))
        for kind in (kind for kind in ADAPTERS if kind not in UNWATCHABLE_KINDS):
            try:
                return kind, validate_source(kind, url)
            except ValueError:
                continue
    raise ValueError("Use a supported company board or a job link from that board, such as Greenhouse, Lever, or Ashby.")


def with_greenhouse_pay(posting, ranges, *, salary=None):
    raw = {**(posting.get("raw") or {}), "pay_input_ranges": ranges}
    if salary is None:
        salary, _ = ADAPTERS["greenhouse"].salary(raw)
    return {**posting, "raw": raw, "salary": salary}


def posting_employment(raw):
    """Read employment types from structured board metadata."""
    candidates = [raw.get(key) for key in ("employmentType", "typeOfEmployment", "timeType")]
    if isinstance(categories := raw.get("categories"), dict):
        candidates.append(categories.get("commitment"))
    types, labels = set(), []
    for value in candidates:
        if isinstance(value, dict):
            value = value.get("label") or value.get("id")
        values = value if isinstance(value, list) else [value]
        for label in values:
            if not isinstance(label, str):
                continue
            if terms := employment_terms(label):
                types.update(terms)
                labels.append(label)
    return {"types": sorted(types), "quote": ", ".join(dict.fromkeys(labels))} if types else None


def _clean_places(places):
    return list(dict.fromkeys(plain(place) for place in places if isinstance(place, str) and plain(place)))


def posting_location(kind, raw):
    """Keep structured workplace and hiring areas separate from display locations."""
    adapter = ADAPTERS.get(kind)
    labels = _clean_places(adapter.places(raw) if adapter else raw.get("place_labels", []))
    stated = re.sub(r"[\s_-]", "", str(raw.get("workplaceType") or "")).casefold()
    workplace = (stated if stated in ("onsite", "hybrid", "remote")
                 else "remote" if raw.get("telecommuting") is True else None)
    if kind in ("greenhouse", "rippling") and not workplace:
        # Greenhouse states the mode in a custom metadata field, and Rippling inside its location labels.
        workplace = next((claim.value.mode for claim in board_facts(kind, raw, {}).work_options.claims
                          if claim.value.mode), None)
    screening = raw.get("screening_locations") or labels
    if adapter and adapter.screening:
        screening = adapter.screening(raw, screening)
    evidence = " | ".join(screening) or "Not disclosed"
    return labels, workplace, evidence
