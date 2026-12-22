"""Career sites that publish structured JobPosting data."""
import json
import re
from decimal import Decimal, InvalidOperation
from functools import partial
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit

from .. import source_http
from .common import Adapter, TENANT, exact_routes, match_opening, opening_path, url_parts
from .facts import no_place

_TEAMTAILOR_DOMAIN = "teamtailor.com"
_FLYLANCE_HOST = "careers.flylance.com"
_TEAMTAILOR_HOST = re.compile(rf"(?:{TENANT}\.{re.escape(_TEAMTAILOR_DOMAIN)}|{re.escape(_FLYLANCE_HOST)})")
_KEYRUS_BOARD_HOST = "keyrusbrazil.teamtailor.com"
_KEYRUS_CAREERS_HOST = "jobs.keyrus.com.br"
# The one employer each single-company careers host serves, named the same for its board and its job links.
SITE_EMPLOYERS = {_FLYLANCE_HOST: "Flylance"}


class MissingPostingSchema(ValueError):
    pass


class PageWithoutPosting(ValueError):
    """A page that answers but publishes no one complete posting: not proof that a posting it held is gone."""


def teamtailor_board_host(host):
    return _KEYRUS_BOARD_HOST if host == _KEYRUS_CAREERS_HOST else host


def teamtailor_public_host(host):
    return _KEYRUS_CAREERS_HOST if host == _KEYRUS_BOARD_HOST else host


def _teamtailor_opening(parts, path):
    host = teamtailor_board_host(parts.hostname)
    if _TEAMTAILOR_HOST.fullmatch(host) and (match := re.fullmatch(r"/jobs/(\d+)(?:-[A-Za-z0-9-]+)?", path)):
        return SITE_EMPLOYERS.get(host, host.split(".")[0]), f"https://{host}/jobs", match[1]
    return None


class JobBoardHTML(HTMLParser):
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


def _schema_items(data):
    if isinstance(data, list):
        for item in data:
            yield from _schema_items(item)
    elif isinstance(data, dict):
        yield data
        yield from _schema_items(data.get("@graph"))


def _is_job_posting(item):
    kind = item.get("@type")
    return kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind)


def fetch_page(url):
    """A page's text, or None when the page is gone."""
    try:
        return source_http.fetch_text(url)
    except HTTPError as exc:
        if exc.code in (404, 410):
            exc.close()
            return None
        raise


def page_job_postings(url):
    """Every JobPosting in a page's JSON-LD, including inside a list or @graph. None when the page is gone."""
    html = fetch_page(url)
    return None if html is None else job_postings_from_html(html)


def job_postings_from_html(html):
    """Read structured JobPosting data from an already fetched HTML page."""
    parser = JobBoardHTML()
    parser.feed(html)
    jobs = []
    for script in parser.scripts:
        try:
            data = json.loads(script)
            jobs += [item for item in _schema_items(data) if _is_job_posting(item)]
        except (ValueError, RecursionError):
            continue
    # SEO plugins can repeat a page's posting inside their @graph. Keep the fuller copy.
    postings = {}
    for job in jobs:
        identifier = job.get("identifier")
        same = json.dumps([job.get("title"), job.get("datePosted"),
                           identifier.get("value") if isinstance(identifier, dict) else identifier], default=str)
        if len(job) > len(postings.get(same, {})):
            postings[same] = job
    return list(postings.values())


def _structured_job_detail(source, path, *, suffix="", identify=None):
    host = teamtailor_public_host(urlsplit(source["url"]).hostname)
    url = f"https://{host}{path}{suffix}"
    try:
        jobs = page_job_postings(url)
    except HTTPError as exc:
        if source["kind"] != "teamtailor" or exc.code != 301:
            raise
        jobs = []  # The board moved its pages to the company's own domain. Its feed stays.
    if jobs is None:
        return None
    if not jobs and source["kind"] == "teamtailor":
        raise MissingPostingSchema("Invalid teamtailor posting details")
    if len(jobs) != 1:
        raise ValueError(f"Invalid {source['kind']} posting details")
    return _structured_job(source, url, jobs[0], identify=identify)


def _structured_job(source, url, job, *, identify=None, requisitions=None):
    kind = source["kind"]
    parts = url_parts(url)
    lead = match_opening(ADAPTERS[kind], parts, opening_path(parts)) if parts else None
    if requisitions is not None and (not lead or lead[1] != source["url"] or lead[2] not in requisitions):
        return None
    if not lead or lead[1] != source["url"] or not isinstance(job, dict) or not _is_job_posting(job):
        raise ValueError(f"Invalid {kind} posting details")
    req = lead[2]
    identifier = job.get("identifier")
    value = identifier.get("value") if isinstance(identifier, dict) else identifier
    if type(value) not in (str, int):
        raise ValueError(f"Invalid {kind} posting identifier")
    value = str(value)
    if identify:
        value = identify(url, job, req, value)
    if value != req or not job.get("title") or not job.get("description"):
        raise ValueError(f"Invalid {kind} posting identity or description")
    if parts.hostname == _KEYRUS_BOARD_HOST:
        url = parts._replace(netloc=teamtailor_public_host(parts.hostname)).geturl()
    return schema_posting(job, req, url)


def employer_name(value):
    """A hiringOrganization's name, given as an Organization or as plain text."""
    name = value.get("name") if isinstance(value, dict) else value
    return " ".join(name.split()) if isinstance(name, str) else ""


def address_parts(address):
    """The place names of a JobPosting address, written as text or as a PostalAddress whose region or country may be
    an object of its own, as `{"@type": "Country", "name": "US"}`."""
    if isinstance(address, str):
        return [address.strip()] if address.strip() else []
    if not isinstance(address, dict):
        return []
    parts = [address.get(key) for key in ("addressLocality", "addressRegion", "addressCountry")]
    return [" ".join(part.split()) for part in (part.get("name") if isinstance(part, dict) else part for part in parts)
            if isinstance(part, str) and part.strip()]


def schema_posting(job, req, url):
    """Map a validated JobPosting to the raw row every structured-data adapter returns."""
    requirements = job.get("applicantLocationRequirements") or []
    if isinstance(requirements, dict):
        requirements = [requirements]
    places = [item["name"] for item in requirements if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]]
    screening = list(places)
    locations = job.get("jobLocation") or []
    if isinstance(locations, dict):
        locations = [locations]
    for location in locations:
        if isinstance(location, dict):
            if label := ", ".join(part for part in address_parts(location.get("address")) if not no_place(part)):
                places.append(label)
    return {"jobPosting": job, "id": req, "title": job["title"], "url": url, "description": job["description"],
            "company": employer_name(job.get("hiringOrganization")), "place_labels": places, "screening_locations": screening,
            "workplaceType": "Remote" if job.get("jobLocationType") == "TELECOMMUTE" else None,
            "first_published": job.get("datePosted"), "baseSalary": job.get("baseSalary"),
            "employmentType": job.get("employmentType")}


def _teamtailor_feed(source, *, requisitions=None):
    board = urlsplit(source["url"])
    feed_url = f"https://{teamtailor_public_host(board.hostname)}{board.path}.json"
    page = feed_url
    visited = set()
    while page:
        if page in visited:
            raise ValueError("Repeated Teamtailor feed page")
        visited.add(page)
        feed = source_http.fetch_json(page)
        if (not isinstance(feed, dict) or not str(feed.get("version", "")).startswith("https://jsonfeed.org/version/")
                or not isinstance(feed.get("items"), list)):
            raise ValueError("Invalid Teamtailor feed")
        for item in feed["items"]:
            if not isinstance(item, dict):
                raise ValueError("Invalid Teamtailor feed item")
            url = item.get("url")
            parts = url_parts(url)
            if parts and not _TEAMTAILOR_HOST.fullmatch(teamtailor_board_host(parts.hostname)):
                # The feed links to the company's own domain. The board's address redirects there and names the job
                # the same whether or not the company has one.
                url = parts._replace(netloc=board.netloc).geturl()
            if posting := _structured_job(source, url, item.get("_jobposting"), requisitions=requisitions):
                yield posting
        next_url = feed.get("next_url")
        if next_url is None:
            break
        if not isinstance(next_url, str) or not next_url:
            raise ValueError("Invalid Teamtailor feed pagination")
        page = urljoin(page, next_url)
        parts = url_parts(page)
        if not parts or parts.fragment or page.split("?", 1)[0] != feed_url:
            raise ValueError("Invalid Teamtailor feed pagination")


def _index_targets(source, exact, *, exact_only, suffix=""):
    if not exact_only:
        index = source["url"] + suffix
        parser = JobBoardHTML()
        parser.feed(source_http.fetch_text(index))
        listed = dict(exact_routes(source, ADAPTERS[source["kind"]],
                                   [urljoin(index, link) for link in parser.links], strict=False))
        if not listed:
            raise ValueError(f"{source['name']} returned no recognizable opening links")
        exact.update(listed)
    return sorted(exact.values())


def _strider_id(url, job, req, value):
    return value.split("-", 1)[0]


def _career_board(kind, host, index, name, id_pattern, *, suffix="", allow_slug=False):
    SITE_EMPLOYERS[host] = name

    def lead(parts, path):
        if parts.hostname != host or not (match := re.fullmatch(rf"/{index}/([a-z0-9][a-z0-9-]{{0,159}})", path)):
            return None
        slug = match[1]
        identifier = re.search(rf"(?:^|-)({id_pattern})$", slug)
        if not identifier and not allow_slug:
            return None
        return name, f"https://{host}/{index}", identifier[1] if identifier else slug

    def posting_identifier(url, job, req, value):
        declared = url_parts(job.get("url"))
        actual = urlsplit(url)
        if not declared or declared.hostname != actual.hostname or opening_path(declared) != opening_path(actual):
            raise ValueError(f"Invalid {kind} posting URL")
        if allow_slug and not re.fullmatch(id_pattern, req):
            # Some AgileEngine pages omit their identifier from the public URL.
            return req
        return value.casefold()

    return Adapter(
        ((host,), re.compile(rf"/({index})/?")), lead=lead, salary=schema_salary,
        detail_targets=partial(_index_targets, suffix=suffix),
        fetch_detail=partial(_structured_job_detail, suffix=suffix, identify=posting_identifier),
    )


def structured_salary(salary):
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
    if low and high:
        if low > high:
            return "Not disclosed", None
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
    top = (currency, float(maximum * annual)) if maximum and annual and re.fullmatch(r"[A-Z]{3}", currency) else None
    return " ".join(filter(None, (currency, label, period.lower()))), top


def schema_salary(raw):
    return structured_salary(raw.get("baseSalary"))


ADAPTERS = {
    "strider": Adapter(
        (("www.onstrider.com",), re.compile(r"/(jobs)/?")),
        opening=(r"/jobs/[a-z0-9-]+-(?P<req>[0-9a-f]{8})", "https://{host}/jobs", "Strider"),
        detail_targets=_index_targets, fetch_detail=partial(_structured_job_detail, identify=_strider_id), salary=schema_salary,
    ),
    "teamtailor": Adapter(
        (_TEAMTAILOR_HOST, re.compile(r"/(jobs)/?")),
        lead=_teamtailor_opening,
        read_board=_teamtailor_feed, fetch_detail=_structured_job_detail, salary=schema_salary,
        search_domains=(_TEAMTAILOR_DOMAIN,),
    ),
    "agileengine": _career_board("agileengine", "join.agileengine.com", "open-positions", "AgileEngine", r"id\d+",
                                 suffix="/", allow_slug=True),
    "howdy": _career_board("howdy", "www.howdylatam.com", "careers", "Howdy", r"a1z[a-z0-9]{15}"),
}
