"""Collect public employer boards into normalized, evidence-preserving postings."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from threading import Lock
from time import monotonic, sleep, time
from typing import Protocol
import json
import re
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_RESPONSE_BYTES = 60_000_000
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,99}$")
_HTML_TAG = re.compile(r"</?[A-Za-z][\w:-]*(?=[\s/>])[^<>]*>")
# Labels that place a role in Brazil, or in a region that contains it.
# shortcut: a city listed without its country is recognized only if named here, extend when a board needs it.
_BRAZIL = re.compile(r"\b(?:bra[sz]il|s[aã]o paulo|rio de janeiro|belo horizonte|bras[ií]lia|porto alegre"
                     r"|curitiba|campinas|florian[oó]polis|recife|fortaleza)\b")
_REMOTE = re.compile(r"\b(?:remot[eoa]|distributed|anywhere|work from home)\b")
_OFFICE = re.compile(r"\b(?:hybrid|h[ií]brid[oa]|partially remote|on[ -]?site|in[ -]office|presencial)\b")
_UNPLACED = re.compile(r"\W*(?:remot[eoa]|distributed)?\W*")
_BRAZIL_EXCEPTION = re.compile(
    r"\b(?:(?:excluding|except(?: for)?|exceto|excluindo|fora (?:do|de)|outside(?: of)?|not (?:available|eligible|hiring) in|not open to)"
    r"\s+(?:(?:residents of|candidates in)\s+)?bra[sz]il"
    r"|bra[sz]il\s+(?:is\s+)?(?:excluded|ineligible|not (?:included|eligible|available|supported)))\b"
)
_HIDDEN_TAGS = ("script", "style", "noscript", "svg")
_BLOCK_TAGS = ("p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr")
_TENANT = r"[a-z0-9][a-z0-9-]{0,62}"
_WORKDAY_HOST = re.compile(rf"({_TENANT})\.wd[0-9]+\.myworkdayjobs\.com")
_BREEZY_HOST = re.compile(rf"({_TENANT})\.breezy\.hr")
_TEAMTAILOR_HOST = re.compile(rf"(?:{_TENANT}\.teamtailor\.com|careers\.flylance\.com)")
_TEAMTAILOR_POSTING = re.compile(r"/jobs/(\d+)(?:-[A-Za-z0-9-]+)?")
_STRIDER_POSTING = re.compile(r"/jobs/[a-z0-9-]+-([0-9a-f]{8})")
_WORKDAY_SITE = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}"
_WORKDAY_POSTING = re.compile(rf"/(?:[a-z]{{2}}(?:-[A-Za-z]{{2}})?/)?({_WORKDAY_SITE})(/job/(?:[^/?#]+/)*[^/?#]+)")
_BREEZY_POSTING = re.compile(r"/p/(([0-9a-f]{14})(?:-[A-Za-z0-9-]+)?)")
_SMART_POSTING = re.compile(rf"/({_WORKDAY_SITE})/(\d+)(?:-[^/]+)?")
PUBLIC_JOB_DOMAINS = ("myworkdayjobs.com", "breezy.hr", "jobs.smartrecruiters.com", "teamtailor.com", "careers.flylance.com", "www.onstrider.com", "hirelitt.codelitt.dev")
# kind: (API hosts, board route, query that returns complete postings)
_ROUTES = {
    "ashby": (("api.ashbyhq.com",), re.compile(r"^/posting-api/job-board/([^/]+)/?$"), "includeCompensation=true"),
    "greenhouse": (("boards-api.greenhouse.io",), re.compile(r"^/v1/boards/([^/]+)/jobs/?$"), "content=true"),
    "lever": (("api.lever.co", "api.eu.lever.co"), re.compile(r"^/v0/postings/([^/]+)/?$"), "mode=json"),
    "workable": (("apply.workable.com",), re.compile(r"^/api/v1/widget/accounts/([^/]+)/?$"), "details=true"),
    "workday": (_WORKDAY_HOST, re.compile(rf"/wday/cxs/({_TENANT})/{_WORKDAY_SITE}/jobs/?"), ""),
    "breezy": (_BREEZY_HOST, re.compile(r"/(json)/?"), ""),
    "codelitt": (("hirelitt.codelitt.dev",), re.compile(r"/(careers)/?"), ""),
    "strider": (("www.onstrider.com",), re.compile(r"/(jobs)/?"), ""),
    "teamtailor": (_TEAMTAILOR_HOST, re.compile(r"/(jobs)/?"), ""),
    "smartrecruiters": (("api.smartrecruiters.com",), re.compile(rf"/v1/companies/({_WORKDAY_SITE})/postings/?"), ""),
}


# Public posting hosts: kind, board API endpoint, path of one opening.
_OPENING = r"/([^/]+)/([a-zA-Z0-9_-]+)"
_BOARDS = {
    "jobs.ashbyhq.com": ("ashby", "https://api.ashbyhq.com/posting-api/job-board/{}", _OPENING),
    "jobs.lever.co": ("lever", "https://api.lever.co/v0/postings/{}", _OPENING),
    "jobs.eu.lever.co": ("lever", "https://api.eu.lever.co/v0/postings/{}", _OPENING),
    "job-boards.greenhouse.io": ("greenhouse", "https://boards-api.greenhouse.io/v1/boards/{}/jobs", r"/([^/]+)/jobs/(\d+)"),
    "apply.workable.com": ("workable", "https://apply.workable.com/api/v1/widget/accounts/{}", r"/([^/]+)/j/([A-Za-z0-9]+)"),
}
_BOARDS["boards.greenhouse.io"] = _BOARDS["job-boards.greenhouse.io"]
_GREENHOUSE_EMBEDDERS = {
    ("www.phdata.io", "/jobs"): "phdata",
    ("careers.cookunity.com", "/open-roles"): "cookunity",
}


def greenhouse_embed_url(parts):
    board = _GREENHOUSE_EMBEDDERS.get((parts.hostname, parts.path.rstrip("/")))
    ids = parse_qs(parts.query, keep_blank_values=True).get("gh_jid", []) if board else []
    if len(ids) == 1 and re.fullmatch(r"[0-9]+", ids[0]):
        return f"https://job-boards.greenhouse.io/{board}/jobs/{ids[0]}"
    return None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


# Every outbound request targets an allowlisted host and must not be redirected off it.
OPENER = build_opener(_NoRedirect())

# Share one Workday request slot across tenants and workspace workers.
_WORKDAY_LOCK = Lock()
_WORKDAY_INTERVAL = 0.5
_WORKDAY_MAX_RETRY_WAIT = 15
_WORKDAY_COOLDOWN = 60
_workday_ready_at = 0.0


def https_parts(value):
    """Split an HTTPS URL that has a plain host: no credentials and no explicit port."""
    if not isinstance(value, str):
        raise ValueError("Not an HTTPS URL")
    parts = urlsplit(value.strip())
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.port is not None):
        raise ValueError("Not an HTTPS URL")
    return parts


def validate_source(kind: str, url: str) -> str:
    """Validate and canonicalize an exact supported public ATS board endpoint."""
    if kind not in _ROUTES:
        raise ValueError("Unsupported public ATS endpoint")
    parts = https_parts(url)
    hosts, route, _ = _ROUTES[kind]
    match = route.fullmatch(parts.path)
    slug = unquote(match.group(1)) if match else ""
    host = hosts.fullmatch(parts.hostname) if isinstance(hosts, re.Pattern) else parts.hostname in hosts
    if (not host or parts.fragment or not match
            or (kind == "workday" and host.group(1) != slug)
            or not _SLUG.fullmatch(slug) or slug in (".", "..") or "  " in slug):
        raise ValueError("Unsupported public ATS endpoint")
    # Query parameters are not part of board identity and can carry provider options.
    return urlunsplit(("https", parts.hostname, parts.path.rstrip("/"), "", ""))


def posting_key(kind: str, board_url: str, requisition: str) -> str:
    board = urlsplit(board_url)
    slug = unquote(_ROUTES[kind][1].fullmatch(board.path).group(1))
    if kind in DETAIL_BOARDS:
        slug = board.hostname.split(".")[0] if kind == "breezy" else slug.lower()
    return f"{kind}:{board.hostname}:{slug}:{requisition}"


def detail_board_lead(parts, path):
    """Resolve a public job on a board that can fetch a single posting."""
    for adapter in ADAPTERS.values():
        if isinstance(adapter, _DetailAdapter) and (lead := adapter.lead(parts, path)):
            return lead
    return None


def _parts(url):
    if not isinstance(url, str) or len(url) > 2048 or re.search(r"\s|[\\\x00-\x1f]", url):
        return None
    try:
        parts = https_parts(url)
    except ValueError:
        return None
    return parts if parts.netloc.lower() == parts.hostname and "." in parts.hostname else None


def _opening_path(parts):
    return re.sub(r"/(?:apply|application)$", "", parts.path.rstrip("/"))


def ats_lead(url: str):
    """Derive a board and exact requisition from a supported public job URL."""
    parts = _parts(url)
    if not parts:
        return None
    if embed := greenhouse_embed_url(parts):
        parts = urlsplit(embed)
    path = _opening_path(parts)
    if parts.hostname == "hirelitt.codelitt.dev" and (match := re.fullmatch(r"/careers/([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})", path)):
        return {"name": "Codelitt", "kind": "codelitt", "url": "https://hirelitt.codelitt.dev/careers"}, match[1]
    if parts.hostname == "careers.turing.com" and (match := re.fullmatch(r"/job/(?:apply/)?(\d+)", path)):
        return {"name": "Turing", "kind": "greenhouse",
                "url": "https://boards-api.greenhouse.io/v1/boards/turing/jobs"}, match[1]
    if parts.hostname not in _BOARDS:
        return detail_board_lead(parts, path)
    kind, endpoint, pattern = _BOARDS[parts.hostname]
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
        return lead[0]["kind"], lead[0]["url"]
    parts = _parts(url)
    if parts:
        path = parts.path.rstrip("/")
        if parts.hostname in _BOARDS and re.fullmatch(r"/[^/]+", path):
            kind, endpoint, _ = _BOARDS[parts.hostname]
            return kind, validate_source(kind, endpoint.format(path[1:]))
        if parts.hostname == "jobs.smartrecruiters.com" and re.fullmatch(rf"/{_WORKDAY_SITE}", path):
            return "smartrecruiters", validate_source(
                "smartrecruiters", f"https://api.smartrecruiters.com/v1/companies{path}/postings")
        for kind in SOURCE_KINDS:
            try:
                return kind, validate_source(kind, url)
            except ValueError:
                continue
    raise ValueError("Use a supported company board or a job link from that board, such as Greenhouse, Lever, or Ashby.")


class _VisibleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def _tag(self, tag, step):
        if tag in _HIDDEN_TAGS:
            self.hidden = max(0, self.hidden + step)
        elif not self.hidden and tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_starttag(self, tag, attrs):
        self._tag(tag, 1)

    def handle_endtag(self, tag):
        self._tag(tag, -1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _plain(value):
    text = str(value or "")
    # Greenhouse and Word can wrap escaped markup inside an HTML fragment.
    for _ in range(4):
        if _HTML_TAG.search(text):
            parser = _VisibleText()
            parser.feed(text)
            parser.close()
            text = "".join(parser.parts)
        else:
            decoded = unescape(text)
            if decoded == text:
                break
            text = decoded
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _job_url(value):
    parts = https_parts(value)
    return urlunsplit(("https", parts.netloc.lower(), parts.path, parts.query, ""))


def _fetch(url: str, accept: str, payload=None, *, timeout=25):
    headers = {"Accept": accept, "User-Agent": "rolewatch"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, headers=headers, data=json.dumps(payload).encode() if payload is not None else None)
    if _WORKDAY_HOST.fullmatch(request.host.lower()):
        return _fetch_workday(request, timeout)
    return _read_response(request, timeout)


def _read_response(request, timeout):
    with OPENER.open(request, timeout=timeout) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("ATS response exceeded the size limit")
    return body


def _retry_after(value):
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return float(value)
    try:
        retry_at = parsedate_to_datetime(value)
    except (ValueError, OverflowError):
        return 5
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=UTC)
    return max(0, retry_at.timestamp() - time())


def _fetch_workday(request, timeout):
    global _workday_ready_at
    with _WORKDAY_LOCK:
        for retrying in (False, True):
            wait = _workday_ready_at - monotonic()
            if wait > (_WORKDAY_MAX_RETRY_WAIT if retrying else _WORKDAY_INTERVAL):
                break
            if wait > 0:
                sleep(wait)
            _workday_ready_at = monotonic() + _WORKDAY_INTERVAL
            try:
                return _read_response(request, timeout)
            except HTTPError as error:
                if error.code != 429:
                    raise
                with error:
                    delay = _retry_after((error.headers or {}).get("Retry-After", ""))
                minimum = _WORKDAY_COOLDOWN if retrying else _WORKDAY_INTERVAL
                _workday_ready_at = monotonic() + max(minimum, delay)
        remaining = _workday_ready_at - monotonic()
        raise OSError(f"Workday rate limited requests (HTTP 429). Retry in {remaining:.0f} seconds.")


def _fetch_json(url: str, payload=None, *, timeout=25):
    return json.loads(_fetch(url, "application/json", payload, timeout=timeout))


def collect(source: dict, *, exact_urls=(), known_urls=(), residence="BR") -> list[dict]:
    """Fetch one ATS board and return its listed postings, normalized."""
    kind = source.get("kind")
    source = {**source, "url": validate_source(kind, source.get("url"))}
    if adapter := ADAPTERS.get(kind):
        return adapter.collect(source, exact_urls=exact_urls, known_urls=known_urls, residence=residence)
    if kind == "codelitt":
        from .codelitt import collect as collect_codelitt
        return collect_codelitt(source)
    return _collect_detail_board(source, exact_urls, known_urls, residence)


def _pages(fetch, rows_key, total_key, identity):
    offset, seen = 0, set()
    while True:
        payload = fetch(offset)
        if not isinstance(payload, dict):
            raise ValueError("Invalid paginated ATS response")
        rows, total = payload.get(rows_key), payload.get(total_key)
        if not isinstance(rows, list) or not isinstance(total, int) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Invalid paginated ATS response")
        keys = {identity(row) for row in rows}
        if (not rows and offset < total) or (keys and keys <= seen):
            raise ValueError("ATS pagination stopped before the listing was complete")
        seen.update(keys)
        yield from rows
        offset += len(rows)
        if offset >= total:
            return


def _exact_routes(source, urls, *, strict):
    routes = {}
    for url in urls:
        try:
            parts = https_parts(url)
        except ValueError:
            if strict:
                raise
            continue
        path = _opening_path(parts)
        lead = detail_board_lead(parts, path)
        if not lead or lead[0]["url"].casefold() != source["url"].casefold():
            if strict:
                raise ValueError("Opening link does not belong to this board")
            continue
        routes[lead[1]] = path
    return routes


class _JobBoardHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.scripts = [], []
        self.script = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"])
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self.script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.script = False

    def handle_data(self, data):
        if self.script:
            self.scripts.append(data)


def _structured_job_detail(adapter, source, path):
    url = "https://" + urlsplit(source["url"]).hostname + path + adapter.trailing_slash
    try:
        html = _fetch(url, "text/html").decode("utf-8", errors="replace")
    except HTTPError as exc:
        if exc.code in (404, 410):
            return None
        raise
    parser = _JobBoardHTML()
    parser.feed(html)
    jobs = []
    for script in parser.scripts:
        try:
            data = json.loads(script)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            jobs.append(data)
    if len(jobs) != 1:
        raise ValueError(f"Invalid {source['kind']} posting details")
    return _structured_job(adapter, source, url, jobs[0])


def _structured_job(adapter, source, url, job):
    kind = source["kind"]
    lead = ats_lead(url)
    if not lead or lead[0]["url"] != source["url"] or not isinstance(job, dict) or job.get("@type") != "JobPosting":
        raise ValueError(f"Invalid {kind} posting details")
    req = lead[1]
    identifier = job.get("identifier")
    value = identifier.get("value") if isinstance(identifier, dict) else identifier
    if type(value) not in (str, int):
        raise ValueError(f"Invalid {kind} posting identifier")
    value = adapter.posting_identifier(url, job, req, str(value))
    if value != req or not job.get("title") or not job.get("description"):
        raise ValueError(f"Invalid {kind} posting identity or description")
    deadline = job.get("validThrough")
    if deadline:
        if not isinstance(deadline, str):
            raise ValueError("Invalid posting deadline")
        now = datetime.now(UTC)
        if len(deadline) == 10:
            expired = date.fromisoformat(deadline) < now.date()
        else:
            end = datetime.fromisoformat(deadline)
            expired = (end if end.tzinfo else end.replace(tzinfo=UTC)) <= now
        if expired:
            return None
    requirements = job.get("applicantLocationRequirements") or []
    if isinstance(requirements, dict):
        requirements = [requirements]
    places = [item.get("name") for item in requirements if isinstance(item, dict) and item.get("name")]
    screening = list(places)
    locations = job.get("jobLocation") or []
    if isinstance(locations, dict):
        locations = [locations]
    for location in locations:
        if isinstance(location, dict):
            address = location.get("address") or {}
            if isinstance(address, dict):
                label = ", ".join(str(address[k]) for k in ("addressLocality", "addressRegion", "addressCountry") if address.get(k))
                if label:
                    places.append(label)
    return {"id": req, "title": job["title"], "url": url, "description": job["description"],
            "company": job.get("hiringOrganization"), "place_labels": places, "screening_locations": screening,
            "workplaceType": "Remote" if job.get("jobLocationType") == "TELECOMMUTE" else None,
            "first_published": job.get("datePosted"), "baseSalary": job.get("baseSalary"),
            "employmentType": job.get("employmentType")}


def _collect_detail_board(source, exact_urls, known_urls, residence):
    return ADAPTERS[source["kind"]].collect(source, exact_urls=exact_urls, known_urls=known_urls, residence=residence)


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
    title = _plain(raw.get("title") or raw.get("text") or "")
    url = _job_url(raw.get("jobUrl") or raw.get("absolute_url") or raw.get("hostedUrl") or raw.get("url") or "")
    try:
        application_url = _job_url(raw.get("applyUrl") or raw.get("applicationUrl") or raw.get("application_url"))
    except ValueError:
        application_url = None
    description = _description(kind, raw)
    labels, workplace, evidence = posting_location(kind, raw)
    salary, salary_max = _salary(kind, raw)
    # Workable identifies an opening by its shortcode. Public links vary its case.
    stable_id = str(raw.get("id") or raw.get("shortcode") or "").strip().lower() or url
    return {
        "key": posting_key(kind, source["url"], stable_id), "title": title, "company": source.get("company") or source["name"],
        "url": url, "application_url": application_url, "location": " | ".join(labels) or "Not disclosed",
        "location_evidence": evidence, "description": description,
        "salary": salary, "salary_usd_max": salary_max, "workplace": workplace, "raw": raw,
    }


_TYPES = {
    "fulltime": "full-time", "parttime": "part-time", "contract": "contract",
    "contractor": "contract", "independentcontractor": "contract", "freelance": "contract",
    "temporary": "temporary", "fixedterm": "temporary", "intern": "internship",
    "internship": "internship", "volunteer": "volunteer", "other": "other",
}
_EMPLOYMENT_LABEL = re.compile(
    r"^[ \t]*(?:employment type|job type|time type|contract type|schedule):[ \t]*(.+)$", re.I | re.M,
)


def posting_employment(raw, description):
    """Read employment types from board metadata and explicit description labels."""
    candidates = [raw.get(key) for key in ("employmentType", "typeOfEmployment", "timeType")]
    if isinstance(categories := raw.get("categories"), dict):
        candidates.append(categories.get("commitment"))
    candidates.extend(_EMPLOYMENT_LABEL.findall(description))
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


def _format_description(fields):
    # Remove exact duplicates and format variants contained in a more complete field.
    cleaned = []
    for label, value in fields:
        text = _plain(value)
        if not text: continue
        norm = re.sub(r"\W+", " ", text.casefold()).strip()
        if any(norm == old_norm or (norm and norm in old_norm) for _, old_norm, _ in cleaned):
            continue
        cleaned = [(l, n, t) for l, n, t in cleaned if not (n and n in norm)]
        cleaned.append((label, norm, text))
    return "\n\n".join(f"{label}:\n{text}" if label and label != "Role" else text for label, _, text in cleaned)


def _extended_description(raw):
    fields = [("Role", raw.get("description") or raw.get("descriptionPlain")),
              ("Opening", raw.get("opening") or raw.get("openingPlain")),
              ("Description", raw.get("descriptionBody") or raw.get("descriptionBodyPlain"))]
    for item in raw.get("lists", []) or []:
        if isinstance(item, dict):
            content = item.get("content") or item.get("text")
            label = item.get("text") if item.get("content") else item.get("title") or "Details"
            fields.append((_plain(label), content))
    fields += [("Additional information", raw.get("additionalPlain") or raw.get("additional")),
               ("Compensation", raw.get("salaryDescriptionPlain") or raw.get("salaryDescription"))]
    return _format_description(fields)


def _clean_places(places):
    return list(dict.fromkeys(_plain(place) for place in places if isinstance(place, str) and _plain(place)))


def _description(kind, raw):
    if adapter := ADAPTERS.get(kind):
        return adapter.description(raw)
    return _extended_description(raw)


def _places(kind, raw):
    return ADAPTERS.get(kind, _POSTING_FIELDS).places(raw)


_COUNTRIES = json.loads(Path(__file__).with_name("countries.json").read_text())


def location_for(evidence, residence):
    """Evaluate location labels conservatively, preserving unsupported wording as unknown."""
    text = evidence
    aliases = {"BR": "brazil", "US": "united states", "GB": "united kingdom"}
    patterns = {"LATAM": r"latin america|latam", "SOUTH_AMERICA": r"south america",
                "AMERICAS": r"americas|amer", "EUROPE": r"europe", "EMEA": r"emea", "APAC": r"apac|asia.pacific"}
    south_america = set("AR BO BR CL CO EC FK GF GY PE PY SR UY VE".split())

    def covered(fragment):
        original = fragment
        fragment = fragment.casefold()
        codes = {code for code, country in _COUNTRIES["names"].items() if len(country) > 3 and re.search(r"\b" + re.escape(country.casefold()) + r"\b", fragment)}
        codes.update(code for code, alias in aliases.items() if re.search(r"\b" + re.escape(alias) + r"\b", fragment))
        codes.update(code for code, label in (("US", "US"), ("GB", "UK"), ("BR", "BR")) if re.search(r"\b" + label + r"\b", original))
        if _BRAZIL.search(fragment):
            codes.add("BR")
        regions = [code for code, pattern in patterns.items() if re.search(r"\b(?:" + pattern + r")\b", fragment)]
        for region in regions:
            codes.update(south_america if region == "SOUTH_AMERICA" else _COUNTRIES["regions"][region])
        return codes, regions

    if residence == "BR" and _BRAZIL_EXCEPTION.search(text.casefold()):
        return "excluded"
    if _OFFICE.search(text.casefold()):
        return "excluded"
    # An exception applies to every named country or region in its list.
    excluded_parts = re.findall(r"\b(?:except(?: for)?|excluding|not (?:available|eligible|hiring) in|not open to)\s+([^.;|]+)", text, flags=re.I)
    if any(residence in covered(part)[0] for part in excluded_parts):
        return "excluded"
    country = aliases.get(residence, _COUNTRIES["names"].get(residence, "").casefold())
    if country and re.search(r"\b" + re.escape(country) + r"\s+(?:is )?(?:excluded|ineligible)", text, flags=re.I):
        return "excluded"
    # Remove exception clauses before deciding which places are included.
    included = re.sub(r"\b(?:except(?: for)?|excluding|not (?:available|eligible|hiring) in|not open to)\s+[^.;|]+", "", text, flags=re.I)
    countries, regions = covered(included)
    worldwide = bool(re.search(r"\b(?:worldwide|world|global|international|anywhere(?!\s+in\b))\b", included, flags=re.I))
    if worldwide or residence in countries:
        return "eligible" if _REMOTE.search(included.casefold()) or worldwide or regions else "unknown"
    if regions or countries:
        # A foreign country in a job's location field is a restriction even without "remote".
        # Another unresolved location in a multi-location listing may still be eligible.
        if regions or _REMOTE.search(included.casefold()) or "|" not in included or all(
                covered(place)[0] for place in included.split("|")):
            return "excluded"
    return "unknown"


def posting_location(kind, raw):
    """Keep structured workplace and hiring areas separate from display locations."""
    labels = _places(kind, raw)
    stated = re.sub(r"[\s_-]", "", str(raw.get("workplaceType") or "")).casefold()
    workplace = (stated if stated in ("onsite", "hybrid", "remote")
                 else "remote" if raw.get("telecommuting") is True else None)
    evidence = " | ".join(raw.get("screening_locations") or labels) or "Not disclosed"
    return labels, workplace, evidence


def _structured_salary(salary):
    if not isinstance(salary, dict):
        return "Not disclosed", None
    value = salary.get("value")
    amount = value if isinstance(value, dict) else {"value": value}
    currency = str(salary.get("currency") or "").strip().upper()
    period = str(amount.get("unitText") or "").strip().upper()

    def number(field):
        try:
            n = Decimal(str(amount.get(field)))
        except InvalidOperation:
            return None
        return n if n.is_finite() and 0 < n < 10**12 else None

    low, high, fixed = (number(field) for field in ("minValue", "maxValue", "value"))
    if low and high and low > high:
        return "Not disclosed", None
    if low and high:
        label = f"{low:,f} – {high:,f}"
    elif high:
        label = f"Up to {high:,f}"
    elif low:
        label = f"From {low:,f}"
    elif fixed:
        label = f"{fixed:,f}"
    else:
        return "Not disclosed", None
    maximum = high or fixed
    annual = {"YEAR": 1, "MONTH": 12}.get(period)
    top = float(maximum * annual) if maximum and annual and currency == "USD" else None
    return " ".join(filter(None, (currency, label, period.lower()))), top


def _salary(kind, raw, residence="BR"):
    """Published pay, and its annual USD maximum when the ATS structures one that applies to this role."""
    return ADAPTERS.get(kind, _POSTING_FIELDS).salary(raw, residence)



class Adapter(Protocol):
    kind: str

    def places(self, raw: dict) -> list[str]: ...
    def description(self, raw: dict) -> str: ...
    def salary(self, raw: dict, residence: str) -> tuple[str, float | None]: ...
    def collect(self, source: dict, *, exact_urls=(), known_urls=(), residence="BR") -> list[dict]: ...


class _PostingFields:
    def places(self, raw):
        return _clean_places(raw.get("place_labels", []))

    def description(self, raw):
        return _format_description([("Role", raw.get("content") or raw.get("description"))])

    def salary(self, raw, residence):
        return "Not disclosed", None


# Imported and web-sourced postings also pass through posting_location.
_POSTING_FIELDS = _PostingFields()


class _ListAPIAdapter(_PostingFields):
    def collect(self, source, *, exact_urls=(), known_urls=(), residence="BR"):
        payload = _fetch_json(f"{source['url']}?{_ROUTES[self.kind][2]}")
        jobs = self.rows(payload)
        if not isinstance(jobs, list) or not all(isinstance(raw, dict) for raw in jobs):
            raise ValueError("Invalid ATS response")
        jobs = [raw for raw in jobs if raw.get("isListed") is not False]
        return [_normalize(source, raw) for raw in self.openings(jobs)]

    def rows(self, payload):
        return payload.get("jobs") if isinstance(payload, dict) else None

    def openings(self, rows):
        return rows


class _AshbyAdapter(_ListAPIAdapter):
    kind = "ashby"

    def description(self, raw):
        fields = [("Role", raw.get("descriptionPlain") or raw.get("descriptionHtml")),
                  ("Compensation", raw.get("compensation", {}).get("compensationTierSummary") if isinstance(raw.get("compensation"), dict) else None)]
        return _format_description(fields)

    def places(self, raw):
        places = []
        for item in [raw, *(raw.get("secondaryLocations") or [])]:
            if not isinstance(item, dict) or not isinstance(item.get("location"), str):
                continue
            address = item.get("address") if isinstance(item.get("address"), dict) else {}
            postal = address.get("postalAddress") if isinstance(address.get("postalAddress"), dict) else {}
            label, country = item["location"], str(postal.get("addressCountry") or "")
            # The address resolves a bare city. Beside a bare "Remote" it may only be the employer's.
            if country and country.casefold() not in label.casefold() and not _UNPLACED.fullmatch(label.casefold()):
                label = f"{label}, {country}"
            places.append(label)
        return _clean_places(places)

    def salary(self, raw, residence):
        pay = raw.get("compensation") if isinstance(raw.get("compensation"), dict) else {}
        tiers = [tier for tier in pay.get("compensationTiers") or [] if isinstance(tier, dict)]
        # A titled tier applies only when its location includes the candidate's residence.
        tiers = [tier for tier in tiers if (location_for("remote " + title, residence) == "eligible"
                                            if (title := str(tier.get("title") or "")) else len(tiers) == 1)]
        amounts = [part["maxValue"] for tier in tiers for part in tier.get("components") or []
                   if isinstance(part, dict) and part.get("compensationType") == "Salary"
                   and part.get("interval") == "1 YEAR" and part.get("currencyCode") == "USD"
                   and isinstance(part.get("maxValue"), (int, float))]
        return _plain(pay.get("compensationTierSummary")) or "Not disclosed", max(amounts, default=None)


class _GreenhouseAdapter(_ListAPIAdapter):
    kind = "greenhouse"

    def places(self, raw):
        places = [raw["location"].get("name")] if isinstance(raw.get("location"), dict) else []
        return _clean_places(places)


class _LeverAdapter(_ListAPIAdapter):
    kind = "lever"

    def rows(self, payload):
        return payload

    def description(self, raw):
        return _extended_description(raw)

    def places(self, raw):
        categories = raw.get("categories") if isinstance(raw.get("categories"), dict) else {}
        places = categories.get("allLocations") or [categories.get("location")]
        return _clean_places(places)

    def salary(self, raw, residence):
        top = None
        pay = raw.get("salaryRange") if isinstance(raw.get("salaryRange"), dict) else {}
        low, high = pay.get("min"), pay.get("max")
        if isinstance(low, (int, float)) and isinstance(high, (int, float)) and high > 1:
            interval = str(pay.get("interval") or "").replace("-salary", "").replace("-", " ")
            text = f"{pay.get('currency') or ''} {low:,.0f} – {high:,.0f} {interval}".strip()
            if pay.get("currency") == "USD" and pay.get("interval") == "per-year-salary":
                top = high
        else:
            text = _plain(raw.get("salaryDescriptionPlain") or raw.get("salaryDescription"))
            # Some employers fill the pay field with company boilerplate.
            if len(text) > 300:
                text = ""
        return text or "Not disclosed", top


class _WorkableAdapter(_ListAPIAdapter):
    kind = "workable"

    def places(self, raw):
        places = [", ".join(str(item[key]) for key in ("city", "region", "country") if item.get(key))
                  for item in raw.get("locations") or [] if isinstance(item, dict)]
        return _clean_places(places)

    def openings(self, rows):
        """Workable repeats one shortcode for each recruiting location."""
        grouped, unkeyed = {}, []
        for row in rows:
            key = str(row.get("id") or row.get("shortcode") or "").strip().lower()
            if key:
                grouped.setdefault(key, []).append(row)
            else:
                unkeyed.append(row)
        for matches in grouped.values():
            first = matches[0]
            if len(matches) > 1:
                locations = {
                    json.dumps(location, sort_keys=True, ensure_ascii=False): location
                    for row in matches for location in row.get("locations") or [] if isinstance(location, dict)
                }
                first = {**first, "locations": [locations[key] for key in sorted(locations)]}
            yield first
        yield from unkeyed


class _DetailAdapter(_PostingFields):
    def collect(self, source, *, exact_urls=(), known_urls=(), residence="BR"):
        exact_only = bool(exact_urls)
        exact = _exact_routes(source, exact_urls or known_urls, strict=exact_only)
        targets = self.detail_targets(source, exact, residence, exact_only=exact_only)
        with ThreadPoolExecutor(max_workers=3) as pool:
            rows = [row for row in pool.map(lambda target: self.fetch_detail(source, target), targets)
                    if row is not None]
        return _normalize_board_rows(source, rows)


def _board_lead(kind, name, board, req):
    return {"kind": kind, "name": name, "url": validate_source(kind, board)}, req.lower()


def _board_search_terms(residence):
    return _COUNTRIES["names"].get(residence, residence), "Worldwide remote"


class _SmartRecruitersAdapter(_DetailAdapter):
    kind = "smartrecruiters"

    def lead(self, parts, path):
        if parts.hostname == "jobs.smartrecruiters.com" and (match := _SMART_POSTING.fullmatch(path)):
            name, req = match.groups()
            return _board_lead(self.kind, name, f"https://api.smartrecruiters.com/v1/companies/{name}/postings", req)
        return None

    def detail_targets(self, source, exact, residence, *, exact_only):
        targets = set(exact)
        if not exact_only:
            board = source["url"]
            for params in ({"country": residence.lower()}, *({"q": query} for query in _board_search_terms(residence))):
                for row in _pages(lambda offset: _fetch_json(board + "?" + urlencode(
                    {**params, "offset": offset, "limit": 100})), "content", "totalFound", lambda row: row["id"]):
                    targets.add(str(row["id"]))
        return sorted(targets)

    def fetch_detail(self, source, req):
        if not re.fullmatch(r"\d+", req):
            raise ValueError("Invalid SmartRecruiters posting ID")
        try:
            data = _fetch_json(source["url"] + "/" + req)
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


class _BreezyAdapter(_DetailAdapter):
    kind = "breezy"

    def lead(self, parts, path):
        host = parts.hostname
        if (tenant := _BREEZY_HOST.fullmatch(host)) and (match := _BREEZY_POSTING.fullmatch(path)):
            return _board_lead(self.kind, tenant[1], f"https://{host}/json", match[2])
        return None

    def detail_targets(self, source, exact, residence, *, exact_only):
        rows = _fetch_json(source["url"])
        if not isinstance(rows, list) or not all(isinstance(row, dict) and row.get("id") for row in rows):
            raise ValueError("Invalid Breezy board response")
        return [row for row in rows if not exact_only or row["id"] in exact]

    def salary(self, raw, residence):
        text = _plain(raw["salary"]) if isinstance(raw.get("salary"), str) else ""
        return text or "Not disclosed", None

    class _Description(_VisibleText):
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

    def fetch_detail(self, source, row):
        slug = row.get("friendly_id")
        match = _BREEZY_POSTING.fullmatch(f"/p/{slug}")
        if not match or match[2] != row.get("id") or not row.get("name"):
            raise ValueError("Invalid Breezy listing identity")
        url = source["url"][:-len("/json")] + match[0]
        parser = self._Description()
        parser.feed(_fetch(url, "text/html").decode("utf-8", errors="replace"))
        parser.close()
        description = _plain("".join(parser.parts))
        if not description:
            raise ValueError("Breezy opening lacks a published description")
        locations = [loc for loc in (row.get("locations") or [row.get("location")]) if isinstance(loc, dict)]
        places = [_plain(loc.get("name") or (loc.get("country") or {}).get("name")) for loc in locations]
        remote = [place for place, loc in zip(places, locations)
                  if loc.get("is_remote") is True and not _OFFICE.search(str(loc.get("remote_details")).casefold())]
        workplace = "Remote" if remote else ("OnSite" if locations and all(loc.get("is_remote") is False for loc in locations) else None)
        return {**row, "title": row["name"], "url": url, "description": description,
                "place_labels": places, "screening_locations": remote or places,
                "workplaceType": workplace, "first_published": row.get("published_date")}


class _WorkdayAdapter(_DetailAdapter):
    kind = "workday"

    def lead(self, parts, path):
        host = parts.hostname
        if (tenant := _WORKDAY_HOST.fullmatch(host)) and (match := _WORKDAY_POSTING.fullmatch(path)):
            site, external = match.groups()
            if any(unquote(piece) in (".", "..") or re.search(r"[/\\?#]", unquote(piece)) for piece in external.split("/")[2:]):
                return None
            req = external.rsplit("/", 1)[-1].rsplit("_", 1)[-1]
            if not re.fullmatch(r"[A-Za-z0-9-]+", req):
                return None
            # Some Workday public URLs append the posting revision to a requisition.
            req = re.sub(r"^([A-Za-z]+\d+)-\d+$", r"\1", req)
            board = f"https://{host}/wday/cxs/{tenant[1]}/{site}/jobs"
            return _board_lead(self.kind, tenant[1], board, req)

    def detail_targets(self, source, exact, residence, *, exact_only):
        targets = {"/job/" + path.split("/job/", 1)[1] for path in exact.values()}
        if not exact_only:
            board = source["url"]
            for query in _board_search_terms(residence):
                for row in _pages(lambda offset: _fetch_json(board, {"limit": 20, "offset": offset,
                                  "searchText": query, "appliedFacets": {}}), "jobPostings", "total",
                                  lambda row: row["externalPath"]):
                    path = row["externalPath"]
                    if not isinstance(path, str) or not path.startswith("/job/"):
                        raise ValueError("Invalid Workday listing path")
                    targets.add(path)
        return sorted(targets)

    def fetch_detail(self, source, path):
        board = source["url"][:-len("/jobs")]
        parts = urlsplit(board)
        site = parts.path.rsplit("/", 1)[-1]
        public_url = f"https://{parts.hostname}/{site}{path}"
        if not self.lead(https_parts(public_url), f"/{site}{path}"):
            raise ValueError("Invalid Workday opening path")
        try:
            data = _fetch_json(board + path)
        except HTTPError as exc:
            if exc.code == 403:
                try:
                    if json.loads(exc.read(4096)).get("errorCode") == "S22":
                        return None
                except (ValueError, AttributeError):
                    pass
            raise
        info = data.get("jobPostingInfo") if isinstance(data, dict) else None
        if not isinstance(info, dict):
            raise ValueError("Invalid Workday posting response")
        if info.get("posted") is False or info.get("canApply") is False:
            return None
        job_id, description = info.get("jobReqId"), info.get("jobDescription")
        if not job_id or not info.get("title") or not description:
            raise ValueError("Workday posting lacks an ID, title or description")
        primary = info.get("location")
        # Workday's country describes the primary job location, not the additional options.
        country = (info.get("jobRequisitionLocation") or {}).get("country") or info.get("country") or {}
        country_name = _COUNTRIES["names"].get(country.get("alpha2Code")) or country.get("descriptor")
        if primary and country_name and country_name.casefold() not in primary.casefold():
            primary = f"{primary}, {country_name}"
        locations = [primary, *(info.get("additionalLocations") or [])]
        places = [_plain(value) for value in locations if isinstance(value, str) and value.strip()]
        workplace = {"partially remote": "Hybrid", "hybrid": "Hybrid", "on-site": "OnSite", "onsite": "OnSite",
                     "remote": "Remote", "fully remote": "Remote"}.get(str(info.get("remoteType", "")).casefold())
        return {"id": str(job_id), "title": info["title"], "url": public_url,
                "company": data.get("hiringOrganization"),
                "applyUrl": public_url + "/apply", "description": description,
                "place_labels": places, "screening_locations": places,
                "workplaceType": workplace if len(places) <= 1 else None,
                "first_published": info.get("startDate"), "timeType": info.get("timeType")}


class _StructuredDetailAdapter(_DetailAdapter):
    trailing_slash = ""

    def fetch_detail(self, source, path):
        return _structured_job_detail(self, source, path)

    def posting_identifier(self, url, job, req, value):
        return value

    def salary(self, raw, residence):
        return _structured_salary(raw.get("baseSalary"))


class _TeamtailorAdapter(_StructuredDetailAdapter):
    kind = "teamtailor"

    def lead(self, parts, path):
        host = parts.hostname
        if _TEAMTAILOR_HOST.fullmatch(host) and (match := _TEAMTAILOR_POSTING.fullmatch(path)):
            return _board_lead(self.kind, host.split(".")[0], f"https://{host}/jobs", match[1])
        return None

    def collect(self, source, *, exact_urls=(), known_urls=(), residence="BR"):
        if not exact_urls:
            return _normalize_board_rows(source, self._feed(source))
        return super().collect(source, exact_urls=exact_urls, known_urls=known_urls, residence=residence)

    def detail_targets(self, source, exact, residence, *, exact_only):
        return sorted(exact.values())

    def _feed(self, source):
        feed_url = source["url"] + ".json"
        page = feed_url
        visited = set()
        rows = []
        while page:
            if page in visited:
                raise ValueError("Repeated Teamtailor feed page")
            visited.add(page)
            feed = _fetch_json(page)
            if (not isinstance(feed, dict) or not str(feed.get("version", "")).startswith("https://jsonfeed.org/version/")
                    or not isinstance(feed.get("items"), list)):
                raise ValueError("Invalid Teamtailor feed")
            for item in feed["items"]:
                if not isinstance(item, dict):
                    raise ValueError("Invalid Teamtailor feed item")
                row = _structured_job(self, source, item.get("url"), item.get("_jobposting"))
                if row is not None:
                    rows.append(row)
            next_url = feed.get("next_url")
            if next_url is None:
                break
            if not isinstance(next_url, str) or not next_url:
                raise ValueError("Invalid Teamtailor feed pagination")
            page = urljoin(page, next_url)
            parts = _parts(page)
            if not parts or parts.fragment or page.split("?", 1)[0] != feed_url:
                raise ValueError("Invalid Teamtailor feed pagination")
        return rows


class _IndexDetailAdapter(_StructuredDetailAdapter):
    def detail_targets(self, source, exact, residence, *, exact_only):
        if not exact_only:
            index = source["url"] + self.trailing_slash
            parser = _JobBoardHTML()
            parser.feed(_fetch(index, "text/html").decode("utf-8"))
            listed = _exact_routes(source, [urljoin(index, link) for link in parser.links], strict=False)
            if not listed:
                raise ValueError(f"{source['name']} returned no recognizable opening links")
            exact.update(listed)
        return sorted(exact.values())


class _StriderAdapter(_IndexDetailAdapter):
    kind = "strider"

    def lead(self, parts, path):
        if parts.hostname == "www.onstrider.com" and (match := _STRIDER_POSTING.fullmatch(path)):
            return _board_lead(self.kind, "Strider", "https://www.onstrider.com/jobs", match[1])
        return None

    def posting_identifier(self, url, job, req, value):
        return value.split("-", 1)[0]


class _CareerIndexAdapter(_IndexDetailAdapter):
    allow_slug_without_id = False

    @property
    def route(self):
        return (self.host,), re.compile(rf"/({self.index})/?"), ""

    def lead(self, parts, path):
        if parts.hostname != self.host or not (match := re.fullmatch(rf"/{self.index}/([a-z0-9][a-z0-9-]{{0,159}})", path)):
            return None
        slug = match[1]
        identifier = re.search(rf"(?:^|-)({self.id_pattern})$", slug)
        if not identifier and not self.allow_slug_without_id:
            return None
        return {"kind": self.kind, "name": self.name, "url": f"https://{self.host}/{self.index}"}, identifier[1] if identifier else slug

    def posting_identifier(self, url, job, req, value):
        declared = _parts(job.get("url"))
        actual = urlsplit(url)
        if not declared or declared.hostname != actual.hostname or _opening_path(declared) != _opening_path(actual):
            raise ValueError(f"Invalid {self.kind} posting URL")
        if self.allow_slug_without_id and not re.fullmatch(self.id_pattern, req):
            # Some AgileEngine pages omit their identifier from the public URL.
            return req
        return value.casefold()


class _AgileEngineAdapter(_CareerIndexAdapter):
    kind = "agileengine"
    host = "join.agileengine.com"
    index = "open-positions"
    name = "AgileEngine"
    id_pattern = r"id\d+"
    allow_slug_without_id = True
    trailing_slash = "/"


class _HowdyAdapter(_CareerIndexAdapter):
    kind = "howdy"
    host = "www.howdylatam.com"
    index = "careers"
    name = "Howdy"
    id_pattern = r"a1z[a-z0-9]{15}"


ADAPTERS: dict[str, Adapter] = {
    adapter.kind: adapter for adapter in (
        _AshbyAdapter(), _GreenhouseAdapter(), _LeverAdapter(), _WorkableAdapter(),
        _SmartRecruitersAdapter(),
        _BreezyAdapter(),
        _WorkdayAdapter(),
        _TeamtailorAdapter(),
        _StriderAdapter(), _AgileEngineAdapter(), _HowdyAdapter(),
    )
}
_ROUTES.update({adapter.kind: adapter.route for adapter in ADAPTERS.values() if isinstance(adapter, _CareerIndexAdapter)})
SOURCE_KINDS = tuple(_ROUTES)
DETAIL_BOARDS = frozenset(adapter.kind for adapter in ADAPTERS.values() if isinstance(adapter, _DetailAdapter))
