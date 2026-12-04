"""Resolve public board URLs and collect normalized postings."""
import re
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from contextvars import copy_context
from itertools import batched
from time import monotonic
from urllib.parse import unquote, urlsplit, urlunsplit

from . import source_http
from .boards import breezy, career, codelitt, feeds, smartrecruiters, workday
from .boards.common import (SITE_SLUG, exact_routes, https_parts, match_opening,
                            matches_host, opening_path, plain, url_parts)

_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,99}$")
_JOBGETHER_REPOST_BOARDS = frozenset(
    endpoint.format("jobgether") for kind, endpoint, _ in feeds.PUBLIC_FEEDS.values() if kind == "lever"
)


def is_jobgether_repost_board(board_url):
    return board_url.casefold() in _JOBGETHER_REPOST_BOARDS


def canonical_ats_url(parts):
    host = "job-boards.greenhouse.io" if parts.hostname == "boards.greenhouse.io" else career.teamtailor_public_host(parts.hostname)
    return feeds.greenhouse_embed_url(parts) or urlunsplit(("https", host, opening_path(parts), "", ""))


def validate_source(kind: str, url: str) -> str:
    """Validate and canonicalize an exact supported public ATS board endpoint."""
    if kind not in ADAPTERS:
        raise ValueError("Unsupported public ATS endpoint")
    parts = https_parts(url)
    hostname = career.teamtailor_board_host(parts.hostname) if kind == "teamtailor" else parts.hostname
    hosts, route, _ = ADAPTERS[kind].route
    match = route.fullmatch(parts.path)
    slug = unquote(match.group(1)) if match else ""
    host = matches_host(hosts, hostname)
    if (not host or parts.fragment or not match
            or (kind == "workday" and host.group(1) != slug)
            or not _SLUG.fullmatch(slug) or slug in (".", "..") or "  " in slug):
        raise ValueError("Unsupported public ATS endpoint")
    # Query parameters are not part of board identity and can carry provider options.
    return urlunsplit(("https", hostname, parts.path.rstrip("/"), "", ""))


def posting_key(kind: str, board_url: str, requisition: str) -> str:
    return ADAPTERS[kind].posting_key(kind, board_url, requisition)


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
        for kind in SOURCE_KINDS:
            try:
                return kind, validate_source(kind, url)
            except ValueError:
                continue
    raise ValueError("Use a supported company board or a job link from that board, such as Greenhouse, Lever, or Ashby.")


class PartialBoardRead(Exception):
    def __init__(self, postings, error):
        self.postings = postings
        super().__init__(f"{type(error).__name__}: {error}")


def _board_result(future):
    failure = future.exception()
    if isinstance(failure, PartialBoardRead):
        return failure.postings, failure
    return ((), failure) if failure else (future.result(), None)


def collect_boards(checks, collect_board, *, check_cancelled=None):
    """Finish other board checks before giving throttled Workday boards a second pass."""
    deferred = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for batch in batched(checks, 4):
            if check_cancelled:
                check_cancelled()
            fetching = {}
            for source, options in batch:
                if check_cancelled and source["kind"] == "workday":
                    call_context = workday.request_context(check_cancelled)
                else:
                    call_context = copy_context()
                future = pool.submit(call_context.run, collect_board, source, **options)
                fetching[future] = source, options, monotonic()
            for future in as_completed(fetching):
                source, options, started = fetching[future]
                postings, failure = _board_result(future)
                cause = failure.__cause__ if isinstance(failure, PartialBoardRead) else failure
                if isinstance(cause, workday.WorkdayRateLimited):
                    deferred.append((cause.attempted, source, options, started, postings))
                else:
                    yield source, round((monotonic() - started) * 1000), postings, failure

        retry = workday.request_context(check_cancelled, retry=True)
        # Check boards that were blocked by the shared cooldown before retrying its cause.
        for _, source, options, started, earlier in sorted(deferred, key=lambda item: item[0]):
            if check_cancelled:
                check_cancelled()
            postings, failure = _board_result(pool.submit(retry.run, collect_board, source, **options))
            if earlier and isinstance(failure, (OSError, ValueError, PartialBoardRead)):
                # An incomplete retry cannot invalidate openings verified before the cooldown.
                postings = list({posting["key"]: posting for posting in (*earlier, *postings)}.values())
            yield source, round((monotonic() - started) * 1000), postings, failure


def collect(source: dict, *, exact_urls=(), known_urls=(), skip_titles=None, known_keys=()) -> list[dict]:
    """Fetch one ATS board and return its listed postings, normalized."""
    kind = source.get("kind")
    source = {**source, "url": validate_source(kind, source.get("url"))}
    adapter = ADAPTERS[kind]
    if adapter.read_board and not (exact_urls and adapter.fetch_detail):
        rows = adapter.read_board(source)
        if adapter.fetch_detail:
            return _normalize_board_rows(source, rows)
        return [_normalize(source, row) for row in rows]
    if adapter.fetch_detail:
        exact = exact_routes(source, adapter, exact_urls or known_urls, strict=bool(exact_urls))
        options = ({"skip_titles": skip_titles, "known_keys": known_keys}
                   if kind == "workday" and not exact_urls and skip_titles else {})
        targets = (adapter.detail_targets(source, exact, exact_only=bool(exact_urls), **options)
                   if adapter.detail_targets else sorted(exact.values()))
        rows, error = [], None
        missing_schema = {}
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(copy_context().run, adapter.fetch_detail, source, target) for target in targets]
            try:
                for target, future in zip(targets, futures, strict=True):
                    try:
                        row = future.result()
                        if row is not None:
                            rows.append(row)
                    except career.MissingPostingSchema as exc:
                        missing_schema[target] = exc
                    except (OSError, ValueError) as exc:
                        if error is None or (isinstance(exc, workday.WorkdayRateLimited)
                                             and (exc.attempted or not isinstance(error, workday.WorkdayRateLimited))):
                            error = exc
            except CancelledError:
                pool.shutdown(cancel_futures=True)
                raise
        if missing_schema:
            unresolved = {req: missing_schema[path] for req, path in exact.items() if path in missing_schema}
            try:
                for row in adapter.read_board(source, requisitions=unresolved):
                    rows.append(row)
                    del unresolved[row["id"]]
                    if not unresolved:
                        break
            except (OSError, ValueError) as exc:
                error = error or exc
            # A page without structured data and absent from the feed is still unverified.
            error = error or next(iter(unresolved.values()), None)
        postings = _normalize_board_rows(source, rows)
        if error:
            if not postings:
                raise error
            raise PartialBoardRead(postings, error) from error
        return postings

    payload = source_http.fetch_json(f"{source['url']}?{adapter.route[2]}")
    jobs = adapter.list_rows(payload) if adapter.list_rows else payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list) or not all(isinstance(raw, dict) for raw in jobs):
        raise ValueError("Invalid ATS response")
    jobs = [raw for raw in jobs if raw.get("isListed") is not False]
    if adapter.merge_openings:
        jobs = adapter.merge_openings(jobs)
    return [_normalize(source, raw) for raw in jobs]


def _job_url(value):
    parts = https_parts(value)
    return urlunsplit(("https", parts.netloc.lower(), parts.path, parts.query, ""))


def _normalize_board_rows(source, rows):
    postings = {}
    for row in rows:
        employer = row.get("company")
        company = employer.get("name") if isinstance(employer, dict) else None
        posting = _normalize({**source, "company": company or source["name"]}, row)
        postings[posting["key"]] = posting
    return list(postings.values())


def _normalize(source: dict, raw: dict) -> dict:
    kind = source["kind"]
    adapter = ADAPTERS[kind]
    title = plain(raw.get("title") or raw.get("text") or "")
    url = _job_url(raw.get("jobUrl") or raw.get("absolute_url") or raw.get("hostedUrl") or raw.get("url") or "")
    try:
        application_url = _job_url(raw.get("applyUrl") or raw.get("applicationUrl") or raw.get("application_url"))
    except ValueError:
        application_url = None
    description = adapter.description(raw)
    labels, workplace, evidence = posting_location(kind, raw)
    facts = structured_source_facts(kind, raw)
    if kind == "greenhouse" and not workplace and facts.get("workplace"):
        workplace = facts["workplace"][0]["value"]
    salary, cap = adapter.salary(raw)
    if cap and salary == "Not disclosed":
        salary = f"{cap[0]} {cap[1]:,.2f}".removesuffix(".00") + " maximum per year"
    # Workable identifies an opening by its shortcode. Public links vary its case.
    stable_id = str(raw.get("id") or raw.get("shortcode") or "").strip().lower() or url
    return {
        "key": posting_key(kind, source["url"], stable_id), "title": title, "company": source.get("company") or source["name"],
        "url": url, "application_url": application_url, "location": " | ".join(labels) or "Not disclosed",
        "location_evidence": evidence, "description": description,
        "salary": salary, "salary_cap": {"currency": cap[0], "annual_maximum": cap[1]} if cap else None,
        "workplace": workplace, "source_facts": facts, "raw": raw,
    }


def posting_pay_cap(posting):
    cap = posting.get("salary_cap")
    if cap:
        return cap
    if (legacy := posting.get("salary_usd_max")) is not None:
        return {"currency": "USD", "annual_maximum": legacy}
    return None


def structured_source_facts(kind, raw):
    """Preserve structured source evidence without equating worksites to hiring areas."""
    facts = {}

    def add(group, path, value, **scope):
        if value is not None and value != "" and value != [] and value != {}:
            facts.setdefault(group, []).append({"source": path, "value": value, **scope})

    def place(group, path, label=None, country=None, region=None, city=None):
        value = {key: item for key, item in (("label", label), ("country", country),
                                           ("region", region), ("city", city)) if isinstance(item, str) and item}
        add(group, path, value)

    def mode(path, value, **scope):
        if isinstance(value, str):
            cleaned = re.sub(r"[\s_-]", "", value).casefold()
            normalized = {"remote": "remote", "fullyremote": "remote", "hybrid": "hybrid",
                          "partiallyremote": "hybrid", "onsite": "onsite"}.get(cleaned)
            add("workplace", path, normalized, **scope)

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
        add("pay", "pay_input_ranges", raw.get("pay_input_ranges"))
    elif kind == "workday":
        info = raw.get("jobPostingInfo") or {}
        if isinstance(info, dict):
            primary = info.get("jobRequisitionLocation") or {}
            country = primary.get("country") if isinstance(primary, dict) else None
            country = country or info.get("country") or {}
            name = (country.get("alpha2Code") or country.get("descriptor")) if isinstance(country, dict) else None
            place("worksites", "jobPostingInfo.location, jobRequisitionLocation.country", info.get("location"), name)
            for index, label in enumerate(info.get("additionalLocations") or []):
                place("worksites", f"jobPostingInfo.additionalLocations[{index}]", label)
            scope = {"scope": "primary_worksite"} if info.get("additionalLocations") else {}
            mode("jobPostingInfo.remoteType", info.get("remoteType"), **scope)
    elif kind == "smartrecruiters":
        location = raw.get("location") or {}
        if isinstance(location, dict):
            place("worksites", "location", location.get("fullLocation"), location.get("country"),
                  location.get("region"), location.get("city"))
            if location.get("hybrid") is True:
                add("workplace", "location.hybrid", "hybrid")
            elif location.get("remote") is True:
                add("workplace", "location.remote", "remote")
            elif location.get("remote") is False:
                add("workplace", "location.remote", "onsite")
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


def enrich_greenhouse_pay(source, posting):
    """Fetch pay for a selected Greenhouse posting and preserve its public fields."""
    source_url = validate_source("greenhouse", source.get("url"))
    raw = posting.get("raw") or {}
    identifier = str(raw.get("id") or "")
    if not identifier.isdecimal():
        raise ValueError("Invalid Greenhouse posting ID")
    detail = source_http.fetch_json(f"{source_url}/{identifier}?pay_transparency=true", timeout=5, max_bytes=2_000_000)
    if not isinstance(detail, dict) or str(detail.get("id")) != identifier:
        raise ValueError("Invalid Greenhouse posting detail")
    merged = {**raw, "pay_input_ranges": detail.get("pay_input_ranges")}
    return _normalize({**source, "url": source_url}, merged)


_TYPES = {
    "fulltime": "full-time", "parttime": "part-time", "contract": "contract",
    "contractor": "contract", "independentcontractor": "contract", "freelance": "contract",
    "temporary": "temporary", "fixedterm": "temporary", "intern": "internship",
    "internship": "internship", "volunteer": "volunteer", "other": "other",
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
            if term in {"fulltimecontract", "parttimecontract"}:
                types.update((_TYPES[term.removesuffix("contract")], "contract"))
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


ADAPTERS = {
    **feeds.ADAPTERS,
    "workday": workday.ADAPTER,
    "breezy": breezy.ADAPTER,
    "codelitt": codelitt.ADAPTER,
    "smartrecruiters": smartrecruiters.ADAPTER,
    **career.ADAPTERS,
}
SOURCE_KINDS = tuple(ADAPTERS)
DETAIL_BOARDS = frozenset(kind for kind, adapter in ADAPTERS.items() if adapter.fetch_detail)
PUBLIC_JOB_DOMAINS = [
    *feeds.PUBLIC_FEEDS,
    *(domain for adapter in ADAPTERS.values() for domain in adapter.search_domains),
]
