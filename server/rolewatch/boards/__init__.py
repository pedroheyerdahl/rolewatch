"""Supported job boards, posting identity, and structured posting facts."""
import re
from functools import partial
from urllib.parse import unquote, urlsplit, urlunsplit

from . import (bamboohr, breezy, career, codelitt, feeds, forem, icims, jobtech, jsonld, oracle, personio, pinpoint,
               recruitee, rippling, smartrecruiters, successfactors, taleo, workday)
from .common import (SITE_SLUG, add_place_fact, add_source_fact, add_workplace_fact, https_parts,
                     match_opening, matches_host, opening_path, plain, url_parts)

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
ENTERPRISE_KINDS = frozenset({"workday", "icims", "oracle", "taleo", "successfactors"})
DETAIL_BOARDS = frozenset(kind for kind, adapter in ADAPTERS.items() if adapter.fetch_detail)
# The harvest reads these kinds' search domains. Discovery keeps searching only the hosts it searched before idx-2c and idx-2d.
INDEX_ONLY_KINDS = frozenset({"recruitee", "personio", "pinpoint", "bamboohr", "rippling", *ENTERPRISE_KINDS - {"workday"}})
PUBLIC_JOB_DOMAINS = [
    *feeds.PUBLIC_FEEDS,
    *(domain for kind, adapter in ADAPTERS.items() if kind not in INDEX_ONLY_KINDS for domain in adapter.search_domains),
]

_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,99}$")
_JOBGETHER_REPOST_BOARDS = frozenset(
    endpoint.format("jobgether") for kind, endpoint, _ in feeds.PUBLIC_FEEDS.values() if kind == "lever"
)


def is_jobgether_repost_board(board_url):
    return board_url.casefold() in _JOBGETHER_REPOST_BOARDS


def canonical_ats_url(parts):
    host = "job-boards.greenhouse.io" if parts.hostname == "boards.greenhouse.io" else career.teamtailor_public_host(parts.hostname)
    if embed := feeds.greenhouse_embed_url(parts):
        return embed
    url = urlunsplit(("https", host, opening_path(parts), "", ""))
    # Taleo and SuccessFactors identify a posting by its query, so keep it when the path alone loses the lead.
    if not ats_lead(url) and ats_lead(urlunsplit(parts)):
        return urlunsplit(("https", host, opening_path(parts), parts.query, ""))
    return url


def validate_source(kind: str, url: str) -> str:
    """Validate and canonicalize an exact supported public ATS board endpoint."""
    if kind not in ADAPTERS:
        raise ValueError("Unsupported public ATS endpoint")
    parts = https_parts(url)
    hostname = career.teamtailor_board_host(parts.hostname) if kind == "teamtailor" else parts.hostname
    adapter = ADAPTERS[kind]
    hosts, route, _ = adapter.route
    match = route.fullmatch(adapter.route_target(parts))
    slug = unquote(match.group(1)) if match else ""
    host = matches_host(hosts, hostname)
    if (not host or parts.fragment or not match
            or (kind == "workday" and host.group(1) != slug)
            or not _SLUG.fullmatch(slug) or slug in (".", "..") or "  " in slug):
        raise ValueError("Unsupported public ATS endpoint")
    # Query parameters are not part of board identity and can carry provider options.
    return urlunsplit(("https", hostname, parts.path.rstrip("/"), parts.query if adapter.query_route else "", ""))


def posting_key(kind: str, board_url: str, requisition: str) -> str:
    return ADAPTERS[kind].posting_key(kind, board_url, requisition)


def ats_identity_key(key: str) -> str:
    """Convert a native posting key to its persisted opening alias."""
    return "ats:" + key.casefold()


def _detail_board_lead(parts, path):
    for kind, adapter in ADAPTERS.items():
        if lead := match_opening(adapter, parts, path):
            name, endpoint, requisition = lead
            return {"kind": kind, "name": name, "url": validate_source(kind, endpoint)}, requisition
    return None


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
    if parts.hostname not in feeds.PUBLIC_FEEDS:
        return _detail_board_lead(parts, path)
    kind, endpoint, pattern = feeds.PUBLIC_FEEDS[parts.hostname]
    match = re.fullmatch(pattern, path)
    if not match:
        return None
    slug, requisition = match.groups()
    try:
        board_url = validate_source(kind, endpoint.format(slug))
    except ValueError:
        return None
    return {"name": slug, "kind": kind, "url": board_url}, requisition.lower()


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
                "smartrecruiters", f"https://api.smartrecruiters.com/v1/companies{path}/postings")
        for kind in (kind for kind in ADAPTERS if kind not in UNWATCHABLE_KINDS):
            try:
                return kind, validate_source(kind, url)
            except ValueError:
                continue
    raise ValueError("Use a supported company board or a job link from that board, such as Greenhouse, Lever, or Ashby.")


def structured_source_facts(kind, raw):
    """Preserve structured source evidence without equating worksites to hiring areas."""
    facts = {}
    add = partial(add_source_fact, facts)
    place = partial(add_place_fact, facts)
    mode = partial(add_workplace_fact, facts)

    if kind in ("ashby", "lever", "workable"):
        mode("workplaceType", raw.get("workplaceType"))
    for key in ("employmentType", "typeOfEmployment", "timeType"):
        add("employment", key, raw.get(key))
    if kind == "lever":
        categories = raw.get("categories") if isinstance(raw.get("categories"), dict) else {}
        place("worksites", "categories.location, country", categories.get("location"), raw.get("country"))
        for index, label in enumerate(categories.get("allLocations") or []):
            if label != categories.get("location"):
                place("worksites", f"categories.allLocations[{index}]", label)
        add("employment", "categories.commitment", categories.get("commitment"))
        add("pay", "salaryRange", raw.get("salaryRange"))
    elif kind == "ashby":
        for index, item in enumerate([raw, *(raw.get("secondaryLocations") or [])]):
            if not isinstance(item, dict):
                continue
            postal = feeds.ashby_address(item)
            path = "address.postalAddress" if index == 0 else f"secondaryLocations[{index - 1}].address"
            place("worksites", path, item.get("location"), postal.get("addressCountry"),
                  postal.get("addressRegion"), postal.get("addressLocality"))
        add("pay", "compensation", raw.get("compensation"))
    elif kind == "greenhouse":
        location = raw.get("location") or {}
        if isinstance(location, dict):
            place("worksites", "location.name", location.get("name"))
        for index, field in enumerate(raw.get("metadata") or []):
            if isinstance(field, dict) and str(field.get("name", "")).strip().casefold() == "workplace type":
                mode(f"metadata[{index}].value", field.get("value"))
        _set_greenhouse_pay_fact(facts, raw.get("pay_input_ranges"))
    elif kind == "workday":
        info = raw.get("jobPostingInfo") or {}
        if isinstance(info, dict):
            workday.location_fields(info, facts)
    elif kind == "oracle":
        job = raw.get("requisition") or {}
        if isinstance(job, dict):
            place("worksites", "PrimaryLocation, PrimaryLocationCountry", job.get("PrimaryLocation"),
                  job.get("PrimaryLocationCountry"))
            for index, location in enumerate(job.get("secondaryLocations") or []):
                if isinstance(location, dict):
                    place("worksites", f"secondaryLocations[{index}]", location.get("Name"), location.get("CountryCode"))
            mode("WorkplaceType", job.get("WorkplaceType"))
    elif kind == "taleo":
        for index, label in enumerate(raw.get("place_labels") or []):
            place("worksites", f"requisitionList.column[locations][{index}]", label)
    elif kind == "smartrecruiters":
        location = raw.get("location") or {}
        if isinstance(location, dict):
            place("worksites", "location", location.get("fullLocation"), location.get("country"),
                  location.get("region"), location.get("city"))
            if location.get("hybrid") is True:
                add("workplace", "location.hybrid", "hybrid")
            elif location.get("remote") is True:
                add("workplace", "location.remote", "remote")
    elif kind == "breezy":
        for index, location in enumerate(raw.get("locations") or [raw.get("location")]):
            if isinstance(location, dict):
                country = location.get("country") or {}
                place("worksites", f"locations[{index}]", location.get("name"),
                      country.get("name") if isinstance(country, dict) else None)
    elif kind == "workable":
        for index, location in enumerate(raw.get("locations") or []):
            if isinstance(location, dict):
                place("worksites", f"locations[{index}]", country=location.get("country"),
                      region=location.get("region"), city=location.get("city"))
    elif kind == "recruitee":
        for index, location in enumerate(raw.get("locations") or []):
            if isinstance(location, dict):
                place("worksites", f"locations[{index}]", location.get("name"), location.get("country"),
                      location.get("state"), location.get("city"))
        for field, value in (("remote", "remote"), ("hybrid", "hybrid"), ("on_site", "onsite")):
            if raw.get(field) is True:
                mode(field, value)
        add("pay", "salary", recruitee.pay(raw))
    elif kind == "personio":
        place("worksites", "office", raw.get("office"))
        for index, office in enumerate(raw.get("additionalOffices") or []):
            place("worksites", f"additionalOffices[{index}]", office)
        add("pay", "salaryInformation", raw.get("salaryInformation"))
    elif kind == "pinpoint":
        location = raw.get("location") or {}
        if isinstance(location, dict):
            place("worksites", "location", location.get("name"), region=location.get("province"), city=location.get("city"))
        mode("workplace_type", raw.get("workplace_type"))
        add("pay", "compensation", pinpoint.pay(raw))
    elif kind == "bamboohr":
        path, city, region, country = bamboohr.location(raw)
        place("worksites", path, country=country, region=region, city=city)
        if raw.get("isRemote") is True:
            mode("isRemote", "remote")
        else:
            mode("locationType", bamboohr.WORKPLACES.get(str(raw.get("locationType"))))
        add("pay", "compensation", raw.get("compensation"))
    elif kind == "rippling":
        for index, location in enumerate(raw.get("locations") or []):
            place("worksites", f"locations[{index}]", location.get("name"), location.get("country"),
                  location.get("state"), location.get("city"))
            mode(f"locations[{index}].workplaceType", location.get("workplaceType"))
        if not raw.get("locations"):
            for index, label in enumerate(raw.get("workLocations") or []):
                place("worksites", f"workLocations[{index}]", label)
        add("pay", "payRangeDetails", rippling.pay_ranges(raw))
    elif kind == "jobtech":
        address = raw.get("workplace_address") if isinstance(raw.get("workplace_address"), dict) else {}
        place("worksites", "workplace_address", jobtech.places(raw)[0], address.get("country"), address.get("region"),
              address.get("city") or address.get("municipality"))
        for field, label in jobtech.employment(raw):
            add("employment", f"{field}.label", label)
        add("pay", "salary_description", raw.get("salary_description"))
    elif kind == "forem":
        # The country is the two-letter NUTS code among the regions.
        country = next((code for code in raw.get("lieuxtravailregionnuts") or []
                        if isinstance(code, str) and len(code) == 2), None)
        towns = forem.localities(raw)
        for index, label in enumerate(towns or forem.places(raw)):
            place("worksites", f"lieuxtravaillocalite[{index}]" if towns else "lieuxtravailregion", label, country)
        add("employment", "typecontrat", raw.get("typecontrat"))
        add("employment", "regimetravail", raw.get("regimetravail"))
    elif isinstance(job := raw.get("jobPosting"), dict):
        for group, field in (("worksites", "jobLocation"), ("applicant_locations", "applicantLocationRequirements")):
            values = job.get(field) or []
            for index, location in enumerate(values if isinstance(values, list) else [values]):
                if not isinstance(location, dict):
                    continue
                address = location.get("address") or {}
                if not isinstance(address, dict):
                    address = {}
                place(group, f"jobPosting.{field}[{index}]", location.get("name"), address.get("addressCountry"),
                      address.get("addressRegion"), address.get("addressLocality"))
        if job.get("jobLocationType") == "TELECOMMUTE":
            add("workplace", "jobPosting.jobLocationType", "remote")
        add("pay", "jobPosting.baseSalary", job.get("baseSalary"))
    return facts


def _set_greenhouse_pay_fact(facts, ranges):
    facts.pop("pay", None)
    add_source_fact(facts, "pay", "pay_input_ranges", ranges)


def with_greenhouse_pay(posting, ranges, *, salary=None):
    raw = {**(posting.get("raw") or {}), "pay_input_ranges": ranges}
    facts = posting.get("source_facts")
    if facts is None:
        facts = structured_source_facts("greenhouse", raw)
    else:
        facts = dict(facts)
        _set_greenhouse_pay_fact(facts, ranges)
    if salary is None:
        salary, _ = ADAPTERS["greenhouse"].salary(raw)
    return {**posting, "raw": raw, "salary": salary, "source_facts": facts}


_TYPES = {
    "fulltime": "full-time", "parttime": "part-time", "contract": "contract",
    "contractor": "contract", "independentcontractor": "contract", "freelance": "contract",
    "temporary": "temporary", "fixedterm": "temporary", "intern": "internship",
    "internship": "internship", "volunteer": "volunteer", "other": "other",
    "temp": "temporary", "trainee": "internship", "traineeship": "internship",
}
# ATS enums that combine hours with a contract term.
_COMBINED_TYPES = {
    "fulltimecontract": ("full-time", "contract"), "parttimecontract": ("part-time", "contract"),
    "fulltimepermanent": ("full-time",), "parttimepermanent": ("part-time",),
    "permanentfulltime": ("full-time",), "permanentparttime": ("part-time",),
    "fulltimefixedterm": ("full-time", "temporary"), "parttimefixedterm": ("part-time", "temporary"),
    "fixedtermfulltime": ("full-time", "temporary"), "fixedtermparttime": ("part-time", "temporary"),
    "salariedft": ("full-time",), "salariedpt": ("part-time",), "hourlyft": ("full-time",), "hourlypt": ("part-time",),
}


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
            term = re.sub(r"[^a-z]", "", label.casefold())
            if term in _COMBINED_TYPES:
                types.update(_COMBINED_TYPES[term])
                labels.append(label)
            elif term in _TYPES:
                types.add(_TYPES[term])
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
    screening = raw.get("screening_locations") or labels
    if adapter and adapter.screening:
        screening = adapter.screening(raw, screening)
    evidence = " | ".join(screening) or "Not disclosed"
    return labels, workplace, evidence
